use super::{read, Encoder};
use anyhow::{bail, ensure, Context, Result};
use stage_core::{FramePlan, Timeline};
use stage_gpu::{FrameRenderer, Renderer};
use std::{
    collections::BTreeSet,
    fs,
    io::Write,
    path::Path,
    process::{Command, Stdio},
};

/// Only the logical RGBA frame ever crosses the pipe. All sizing is done
/// before chroma subsampling, so odd-sized stages keep exact matte offsets.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Raster {
    content: [u32; 2],
    pub output: [u32; 2],
}

impl Raster {
    pub fn scaled([w, h]: [u32; 2], scale: u32) -> Result<Self> {
        ensure!(scale > 0, "the output must fit at least one logical frame");
        let content = [
            w.checked_mul(scale).context("width overflow")?,
            h.checked_mul(scale).context("height overflow")?,
        ];
        Ok(Self {
            content,
            output: content,
        })
    }
    pub fn movie(logical: [u32; 2], size: [u32; 2], scale: Option<u32>) -> Result<Self> {
        if let Some(s) = scale {
            let mut fit = Self::scaled(logical, s)?;
            // A single extra matte pixel accommodates odd dimensions in 4:2:0.
            let [w, h] = fit.content;
            fit.output = [
                w.checked_next_multiple_of(2).context("width overflow")?,
                h.checked_next_multiple_of(2).context("height overflow")?,
            ];
            return Ok(fit);
        }
        ensure!(
            size.iter().all(|n| n % 2 == 0),
            "4:2:0 output dimensions must be even"
        );
        let fit = Self::scaled(logical, (size[0] / logical[0]).min(size[1] / logical[1]))?;
        Ok(Self {
            output: size,
            ..fit
        })
    }
    fn scale(self) -> String {
        let [w, h] = self.content;
        format!("scale={w}:{h}:flags=neighbor")
    }
    fn movie_filter(self, codec: &str) -> String {
        let [w, h] = self.output;
        let [x, y] = [(w - self.content[0]) / 2, (h - self.content[1]) / 2];
        format!(
            "{},format=rgba,pad={w}:{h}:{x}:{y}:black,setsar=1,{}",
            self.scale(),
            pixel_format(codec)
        )
    }
}

#[cfg(target_os = "windows")]
const HW: &[&str] = &["h264_nvenc", "h264_qsv", "h264_amf"];
#[cfg(target_os = "macos")]
const HW: &[&str] = &["h264_videotoolbox"];
#[cfg(not(any(target_os = "windows", target_os = "macos")))]
const HW: &[&str] = &["h264_nvenc", "h264_qsv", "h264_vaapi"];
const X264: &str = "libx264";

fn exact_palette(colors: &BTreeSet<[u8; 3]>) -> [u8; 256 * 4] {
    let mut table = [0u8; 256 * 4];
    let fill = colors.iter().next().copied().unwrap_or([0, 0, 0]);
    for i in 0..256 {
        let rgb = colors.iter().nth(i).copied().unwrap_or(fill);
        table[i * 4] = rgb[0];
        table[i * 4 + 1] = rgb[1];
        table[i * 4 + 2] = rgb[2];
        table[i * 4 + 3] = 255;
    }
    table
}

fn ffmpeg() -> Command {
    let mut cmd = Command::new("ffmpeg");
    cmd.args(["-hide_banner", "-nostdin", "-loglevel", "error", "-y"]);
    cmd
}

fn pixel_format(codec: &str) -> &'static str {
    match codec {
        "h264_vaapi" => "format=nv12,hwupload",
        "h264_qsv" | "h264_amf" => "format=nv12",
        _ => "format=yuv420p",
    }
}

fn command(codec: &str) -> Command {
    let mut cmd = ffmpeg();
    if codec == "h264_vaapi" {
        cmd.args(["-vaapi_device", "/dev/dri/renderD128"]);
    }
    cmd
}

/// A compiled encoder can be present on machines without the associated device.
fn probe() -> Result<(Vec<&'static str>, Vec<&'static str>)> {
    let listing = ffmpeg()
        .arg("-encoders")
        .output()
        .context("run ffmpeg -encoders")?;
    ensure!(listing.status.success(), "ffmpeg encoder listing failed");
    let text = String::from_utf8_lossy(&listing.stdout);
    let installed: Vec<_> = HW
        .iter()
        .copied()
        .filter(|codec| {
            text.lines()
                .any(|l| l.split_whitespace().nth(1) == Some(*codec))
        })
        .collect();
    let mut working = vec![];
    for &codec in &installed {
        let result = command(codec)
            .args([
                "-f",
                "lavfi",
                "-i",
                "color=black:s=320x240:r=30",
                "-frames:v",
                "1",
                "-vf",
                pixel_format(codec),
                "-c:v",
                codec,
                "-f",
                "null",
                "-",
            ])
            .output()?;
        if result.status.success() {
            working.push(codec);
        }
    }
    Ok((installed, working))
}

pub fn inspect() -> Result<()> {
    let (installed, working) = probe()?;
    println!("ffmpeg H.264 hardware (compiled) {installed:?}");
    println!("ffmpeg H.264 hardware (tested) {working:?}");
    Ok(())
}

pub struct Clip<'a> {
    renderer: Renderer,
    timeline: &'a Timeline,
    base: &'a Path,
    fps: u32,
    start: u64,
    frames: u64,
}

impl<'a> Clip<'a> {
    pub fn new(
        timeline: &'a Timeline,
        base: &'a Path,
        fps: u32,
        start: u64,
        end: u64,
    ) -> Result<Self> {
        ensure!(
            start < end && end <= timeline.total_duration_ms,
            "expected 0 <= start < end <= timeline duration"
        );
        let frames = (end - start)
            .checked_mul(fps.into())
            .context("frame count overflow")?
            .div_ceil(1000);
        Ok(Self {
            renderer: Renderer::new(),
            timeline,
            base,
            fps,
            start,
            frames,
        })
    }
    fn input(&self, codec: &str) -> Command {
        let [w, h] = self.timeline.size;
        let mut cmd = command(codec);
        cmd.args([
            "-f",
            "rawvideo",
            "-pixel_format",
            "rgba",
            "-video_size",
            &format!("{w}x{h}"),
            "-framerate",
            &self.fps.to_string(),
            "-i",
            "pipe:0",
        ]);
        cmd
    }
    fn plan(&self, index: u64) -> FramePlan {
        if self.start == 0 {
            self.timeline.frame(index, self.fps)
        } else {
            self.timeline
                .at(self.start + (index as u128 * 1000 / self.fps as u128) as u64)
        }
    }
    fn pipe(&mut self, cmd: &mut Command) -> Result<()> {
        let mut child = cmd.stdin(Stdio::piped()).spawn().context("start ffmpeg")?;
        // Close stdin and reap on every render/write failure too.
        let result = (|| -> Result<()> {
            let mut pipe = child.stdin.take().context("open ffmpeg pipe")?;
            let mut reader = read(self.base);
            for index in 0..self.frames {
                let plan = self.plan(index);
                let rgba = self.renderer.render(&plan, 1, &mut reader)?;
                pipe.write_all(&rgba).context("feed ffmpeg")?;
            }
            Ok(())
        })();
        let status = child.wait()?;
        result?;
        ensure!(status.success(), "ffmpeg exited with {status}");
        Ok(())
    }
    pub fn gif(&mut self, raster: Raster, out: &Path) -> Result<()> {
        // Build an exact 256-entry palette when the clip uses <= 256 unique RGB
        // colors to prevent FFmpeg palettegen from drifting dark tones.
        let palette = tempfile::NamedTempFile::new()?.into_temp_path();
        let mut colors = BTreeSet::new();
        let mut reader = read(self.base);
        for index in 0..self.frames {
            let plan = self.plan(index);
            let rgba = self.renderer.render(&plan, 1, &mut reader)?;
            for px in rgba.as_chunks::<4>().0 {
                colors.insert([px[0], px[1], px[2]]);
                if colors.len() > 256 {
                    break;
                }
            }
            if colors.len() > 256 {
                break;
            }
        }
        if colors.len() <= 256 {
            fs::write(&palette, exact_palette(&colors))?;
        } else {
            self.pipe(
                self.input("")
                    .args([
                        "-vf",
                        "palettegen=reserve_transparent=0",
                        "-f",
                        "rawvideo",
                        "-pix_fmt",
                        "rgba",
                    ])
                    .arg(&palette),
            )?;
        }
        let graph = format!(
            "[0:v]{},format=bgra[scaled];[scaled][1:v]paletteuse=dither=none",
            raster.scale()
        );
        self.pipe(
            self.input("")
                .args([
                    "-f",
                    "rawvideo",
                    "-pixel_format",
                    "rgba",
                    "-video_size",
                    "16x16",
                    "-i",
                ])
                .arg(&palette)
                .args([
                    "-filter_complex",
                    &graph,
                    "-loop",
                    "0",
                    "-gifflags",
                    "-transdiff",
                    "-f",
                    "gif",
                ])
                .arg(out),
        )
    }
    fn movie(&mut self, raster: Raster, audio: &Path, out: &Path, codec: &str) -> Result<()> {
        let mut cmd = self.input(codec);
        cmd.arg("-i").arg(audio).args([
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-sws_flags",
            "neighbor",
            "-vf",
            &raster.movie_filter(codec),
            "-c:v",
            codec,
        ]);
        if codec == X264 {
            cmd.args(["-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p"]);
        } else {
            cmd.args(["-b:v", "32M"]);
        }
        self.pipe(
            cmd.args([
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-ar",
                "48000",
                "-movflags",
                "+faststart",
                "-f",
                "mp4",
            ])
            .arg(out),
        )
    }
    pub fn mp4(&mut self, raster: Raster, audio: &Path, out: &Path, mode: Encoder) -> Result<()> {
        if mode != Encoder::Software {
            for codec in probe()?.1 {
                // A small probe can succeed even if this resolution is unsupported.
                match self.movie(raster, audio, out, codec) {
                    Ok(()) => {
                        eprintln!("encoder={codec}");
                        return Ok(());
                    }
                    Err(err) => eprintln!("{codec} failed ({err:#})"),
                }
            }
            if mode == Encoder::Hw {
                bail!("no working H.264 hardware encoder for this output")
            }
        }
        eprintln!("encoder={X264}");
        self.movie(raster, audio, out, X264)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn integer_matte_and_odd_dock() {
        let uhd = [3840, 2160];
        let full = Raster::movie([240, 135], uhd, None).unwrap();
        assert_eq!(full.content, uhd);
        let dock = Raster::movie([240, 179], uhd, None).unwrap();
        assert_eq!(dock.content, [2880, 2148]);
        assert!(dock.movie_filter(X264).contains("pad=3840:2160:480:6"));
        let odd = Raster::movie([240, 179], uhd, Some(3)).unwrap();
        assert_eq!(odd.output, [720, 538]);
        assert_eq!(odd.content, [720, 537]);
        assert!(Raster::movie([240, 179], [180, 120], None).is_err());
        assert!(Raster::scaled([240, 179], u32::MAX).is_err());
    }
}
