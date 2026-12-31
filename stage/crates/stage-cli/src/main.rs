//! Headless host. Paths passed to the shared engines are already manifest-relative.
mod video;

use std::{
    fs,
    io::BufWriter,
    path::{Path, PathBuf},
};

use anyhow::{ensure, Context, Result};
use clap::{Args, Parser, ValueEnum};
use stage_audio::{Mixer, RATE};
use stage_core::{list, string, Timeline};
use stage_gpu::{FrameRenderer, Renderer};
use video::{Clip, Raster};

#[derive(ValueEnum, Clone, Copy, Debug, PartialEq)]
enum Encoder {
    Auto,
    Hw,
    Software,
}

#[derive(Args)]
struct Output {
    /// Compiled timeline.json
    timeline: PathBuf,
    #[arg(long)]
    out: PathBuf,
    /// Directory used for relative pack mounts (defaults to the timeline's parent)
    #[arg(long)]
    base_dir: Option<PathBuf>,
}

#[derive(Parser)]
#[command(version, about = "Play a compiled timeline into a file")]
enum Cli {
    /// Show timeline, graphics adapter and FFmpeg encoder capabilities
    Inspect { timeline: PathBuf },
    /// Save a sharp, integer-scaled RGBA PNG
    RenderFrame {
        #[command(flatten)]
        output: Output,
        #[arg(long)]
        at_ms: u64,
        #[arg(long, default_value_t = 1, value_parser = clap::value_parser!(u32).range(1..))]
        scale: u32,
    },
    /// Mix the full timeline into a 48 kHz stereo WAV
    RenderAudio {
        #[command(flatten)]
        output: Output,
    },
    /// Export a half-open interval with one global GIF palette
    RenderGif {
        #[command(flatten)]
        output: Output,
        #[arg(long, default_value_t = 30, value_parser = clap::value_parser!(u32).range(1..=100))]
        fps: u32,
        #[arg(long, default_value_t = 4, value_parser = clap::value_parser!(u32).range(1..))]
        scale: u32,
        #[arg(long, default_value_t = 0)]
        start_ms: u64,
        #[arg(long)]
        end_ms: Option<u64>,
    },
    /// Export H.264 + AAC. Defaults to a centered integer fit in 3840×2160.
    RenderMp4 {
        #[command(flatten)]
        output: Output,
        #[arg(long, default_value_t = 60, value_parser = clap::value_parser!(u32).range(1..))]
        fps: u32,
        #[arg(long, requires = "height")]
        width: Option<u32>,
        #[arg(long, requires = "width")]
        height: Option<u32>,
        #[arg(long, conflicts_with_all=["width","height"], value_parser = clap::value_parser!(u32).range(1..))]
        scale: Option<u32>,
        #[arg(long, value_enum, default_value = "auto")]
        encoder: Encoder,
    },
}

fn load(path: &Path) -> Result<Timeline> {
    let json = fs::read_to_string(path).with_context(|| path.display().to_string())?;
    Timeline::load(&json).with_context(|| format!("load {}", path.display()))
}

fn read(base: &Path) -> impl FnMut(&str) -> Result<Vec<u8>> + '_ {
    |file| {
        let path = base.join(file);
        fs::read(&path).with_context(|| path.display().to_string())
    }
}

fn wav(timeline: &Timeline, base: &Path, path: &Path) -> Result<()> {
    let mixer = Mixer::new(timeline, read(base))?;
    let spec = hound::WavSpec {
        channels: 2,
        sample_rate: RATE,
        bits_per_sample: 16,
        sample_format: hound::SampleFormat::Int,
    };
    let mut writer = hound::WavWriter::new(BufWriter::new(fs::File::create(path)?), spec)?;
    let mut block = [[0.; 2]; 4096];
    for start in (0..mixer.frames).step_by(block.len()) {
        let len = (mixer.frames - start).min(block.len());
        mixer.render(start, &mut block[..len]);
        for frame in &block[..len] {
            for sample in frame {
                writer.write_sample((sample * i16::MAX as f32).round() as i16)?;
            }
        }
    }
    writer.finalize()?;
    Ok(())
}

fn output_parent(path: &Path) -> Result<&Path> {
    ensure!(path.file_name().is_some(), "missing output filename");
    match path.parent() {
        Some(dir) if !dir.as_os_str().is_empty() => Ok(dir),
        _ => Ok(Path::new(".")),
    }
}

impl Cli {
    fn run(&self) -> Result<()> {
        let output = match self {
            Self::Inspect { timeline } => {
                let t = load(timeline)?;
                println!(
                    "version={} scenes={} beats={} assets={} total_duration_ms={}",
                    string(&t.data["version"]),
                    list(&t.data["scenes"]).len(),
                    t.beats.len(),
                    t.data["assets"].as_object().map_or(0, |a| a.len()),
                    t.total_duration_ms
                );
                println!(
                    "logical_canvas={}x{} frame={}x{} layout={}",
                    t.canvas[0],
                    t.canvas[1],
                    t.size[0],
                    t.size[1],
                    string(&t.data["stage"]["dialogue_box"]["layout"])
                );
                println!("adapter={}", Renderer::new().adapter());
                return video::inspect();
            }
            Self::RenderFrame { output, .. }
            | Self::RenderAudio { output }
            | Self::RenderGif { output, .. }
            | Self::RenderMp4 { output, .. } => output,
        };
        let timeline = load(&output.timeline)?;
        let base = output
            .base_dir
            .as_deref()
            .or_else(|| output.timeline.parent())
            .unwrap_or(Path::new("."));
        let logical = timeline.size.map(|n| n as u32);
        ensure!(logical.iter().all(|n| *n > 0), "empty canvas");
        // Publish atomically only once the complete output is ready.
        let parent = output_parent(&output.out)?;
        fs::create_dir_all(parent)?;
        let temp = tempfile::NamedTempFile::new_in(parent)?.into_temp_path();
        match *self {
            Self::RenderFrame { at_ms, scale, .. } => {
                let [w, h] = Raster::scaled(logical, scale)?.output;
                let rgba = Renderer::new().render(
                    &timeline.at(at_ms.min(timeline.total_duration_ms)),
                    scale,
                    &mut read(base),
                )?;
                image::save_buffer_with_format(
                    &temp,
                    &rgba,
                    w,
                    h,
                    image::ColorType::Rgba8,
                    image::ImageFormat::Png,
                )?;
            }
            Self::RenderAudio { .. } => wav(&timeline, base, &temp)?,
            Self::RenderGif {
                fps,
                scale,
                start_ms,
                end_ms,
                ..
            } => {
                let raster = Raster::scaled(logical, scale)?;
                let end = end_ms.unwrap_or(timeline.total_duration_ms);
                Clip::new(&timeline, base, fps, start_ms, end)?.gif(raster, &temp)?;
            }
            Self::RenderMp4 {
                fps,
                width,
                height,
                scale,
                encoder,
                ..
            } => {
                let raster = Raster::movie(
                    logical,
                    [width.unwrap_or(3840), height.unwrap_or(2160)],
                    scale,
                )?;
                let mut clip = Clip::new(&timeline, base, fps, 0, timeline.total_duration_ms)?;
                let audio = tempfile::NamedTempFile::new()?.into_temp_path();
                wav(&timeline, base, &audio)?;
                clip.mp4(raster, &audio, &temp, encoder)?;
            }
            Self::Inspect { .. } => unreachable!(),
        }
        temp.persist(&output.out)?;
        println!("{}", output.out.display());
        Ok(())
    }
}

fn main() -> Result<()> {
    Cli::parse().run()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exclusive_output_size_and_nonzero_rates() {
        for args in [
            "--width 1200",
            "--height 600",
            "--width 1200 --height 600 --scale 4",
            "--scale 0",
            "--fps 0",
        ] {
            let cmd = format!("stage-cli render-mp4 t --out o {args}");
            assert!(Cli::try_parse_from(cmd.split_whitespace()).is_err());
        }
        let cmd = "stage-cli render-mp4 t --out o --width 1200 --height 600 --encoder hw";
        assert!(Cli::try_parse_from(cmd.split_whitespace()).is_ok());
    }

    #[test]
    fn bare_filename_normalizes_parent_to_dot() {
        assert_eq!(output_parent(Path::new("frame.png")).unwrap(), Path::new("."));
        assert_eq!(output_parent(Path::new("dir/frame.png")).unwrap(), Path::new("dir"));
        assert!(output_parent(Path::new("/")).is_err());
    }
}
