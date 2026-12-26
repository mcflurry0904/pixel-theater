//! Exercise the installed media tools and the actual CLI, including asset lookup
//! from outside the timeline directory. All generated media is ephemeral.
use image::{Rgb, RgbImage};
use serde_json::Value;
use sha2::{Digest, Sha256};
use stage_core::Timeline;
use stage_gpu::{Cpu, FrameRenderer};
use std::{fs, path::Path, process::Command};

fn run(cmd: &mut Command) -> Vec<u8> {
    let result = cmd.output().unwrap_or_else(|e| panic!("{cmd:?}: {e}"));
    assert!(
        result.status.success(),
        "{cmd:?}: {}",
        String::from_utf8_lossy(&result.stderr)
    );
    result.stdout
}

fn probe(file: &Path) -> Value {
    let bytes = run(Command::new("ffprobe")
        .args([
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
        ])
        .arg(file));
    serde_json::from_slice(&bytes).unwrap()
}

fn frame(file: &Path, index: u32, w: u32, h: u32) -> RgbImage {
    let bytes = run(Command::new("ffmpeg")
        .args(["-v", "error", "-i"])
        .arg(file)
        .args([
            "-vf",
            &format!(r"select=eq(n\,{index})"),
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ]));
    assert_eq!(bytes.len(), (w * h * 3) as usize);
    RgbImage::from_raw(w, h, bytes).unwrap()
}

fn reference(t: &Timeline, base: &Path, time: u64) -> RgbImage {
    let pixels = Cpu::default()
        .render(&t.at(time), 1, &mut |p| Ok(fs::read(base.join(p))?))
        .unwrap();
    let rgba = image::RgbaImage::from_raw(240, 179, pixels).unwrap();
    image::DynamicImage::from(rgba).into_rgb8()
}

fn exact_blocks(img: &RgbImage, source: &RgbImage) {
    assert_eq!(img.dimensions(), (960, 716));
    assert!(source.pixels().any(|c| c.0.iter().any(|&v| v > 128)));
    for (x, y, rgb) in img.enumerate_pixels() {
        assert_eq!(rgb, source.get_pixel(x / 4, y / 4), "at ({x},{y})");
    }
}

fn brightness(pixel: &Rgb<u8>) -> i32 {
    let [r, g, b] = pixel.0.map(i32::from);
    (77 * r + 150 * g + 29 * b) / 256
}

fn check_matte_and_edges(movie: &RgbImage, source: &RgbImage) {
    // A lossy 4:2:0 stream permits small channel errors. Compare luma at
    // cell centers and ensure strong edges still occur on the 12x grid.
    for (x, y) in [(470, 1080), (3370, 1080), (1920, 1), (1920, 2158)] {
        assert!(brightness(movie.get_pixel(x, y)) < 10);
    }
    let (mut edges, mut sharp, mut error) = (0, 0, 0);
    for (x, y, rgb) in source.enumerate_pixels() {
        let (u, v) = (480 + x * 12, 6 + y * 12);
        let sample = |dx| brightness(movie.get_pixel(u + dx, v + 6));
        let expected = brightness(rgb);
        error += (sample(6) - expected).abs();
        if x > 0 && (expected - brightness(source.get_pixel(x - 1, y))).abs() > 60 {
            edges += 1;
            if (sample(0) - brightness(movie.get_pixel(u - 1, v + 6))).abs() > 40 {
                sharp += 1;
            }
        }
    }
    let mae = error as f32 / (240. * 179.);
    eprintln!("4K luma MAE {mae:.3}, sharp edges {sharp}/{edges}");
    assert!(mae < 8. && edges > 50 && sharp * 10 >= edges * 9);
}

fn duration(stream: &Value) -> f64 {
    stream["duration"].as_str().unwrap().parse().unwrap()
}

#[test]
fn headless_exports() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../fixtures");
    let path = root.join("timeline.json");
    let timeline = Timeline::load(&fs::read_to_string(&path).unwrap()).unwrap();
    let seconds = timeline.total_duration_ms as f64 / 1000.;
    let temp = tempfile::tempdir().unwrap();
    let cli = |action: &str| {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_stage-cli"));
        cmd.current_dir(temp.path()).arg(action).arg(&path);
        cmd
    };
    let export = |action: &str, args: &[&str], name: &str| {
        run(cli(action).args(args).args(["--out", name]));
        temp.path().join(name)
    };
    let summary = String::from_utf8(run(&mut cli("inspect"))).unwrap();
    assert!(summary.contains("adapter=") && summary.contains("ffmpeg"));
    eprintln!("{summary}");

    let expected = reference(&timeline, &root, 800);
    let png_args = ["--at-ms", "800", "--scale", "4"];
    let png = export("render-frame", &png_args, "one.png");
    let again = export("render-frame", &png_args, "two.png");
    let hash = Sha256::digest(fs::read(&png).unwrap());
    assert_eq!(hash, Sha256::digest(fs::read(again).unwrap()));
    exact_blocks(&image::open(&png).unwrap().into_rgb8(), &expected);
    eprintln!("PNG 960x716 @ 800ms SHA256 {hash:x} (two identical renders)");

    let audio = export("render-audio", &[], "audio.wav");
    let mut reader = hound::WavReader::open(&audio).unwrap();
    let spec = reader.spec();
    assert_eq!(
        (spec.sample_rate, spec.channels, spec.bits_per_sample),
        (48000, 2, 16)
    );
    assert_eq!(reader.duration() as u64, timeline.total_duration_ms * 48);
    let peak = reader
        .samples::<i16>()
        .map(|v| v.unwrap().unsigned_abs())
        .max()
        .unwrap();
    assert!((1..32767).contains(&peak));
    eprintln!(
        "WAV 48000 Hz stereo s16 {} frames, peak {peak}",
        reader.duration()
    );

    let gif = export(
        "render-gif",
        &[
            "--fps",
            "30",
            "--scale",
            "4",
            "--start-ms",
            "0",
            "--end-ms",
            "1000",
        ],
        "clip.gif",
    );
    let info = probe(&gif);
    let stream = &info["streams"][0];
    assert_eq!(stream["codec_name"], "gif");
    assert_eq!(
        (stream["width"].as_u64(), stream["height"].as_u64()),
        (Some(960), Some(716))
    );
    assert_eq!(stream["nb_frames"], "30");
    assert!((duration(stream) - 1.).abs() <= 0.011);
    exact_blocks(&frame(&gif, 24, 960, 716), &expected);
    eprintln!(
        "GIF 960x716 30 frames {}s, exact RGB @ 800ms",
        duration(stream)
    );

    let mp4 = export(
        "render-mp4",
        &[
            "--fps",
            "60",
            "--encoder",
            "auto",
            "--width",
            "3840",
            "--height",
            "2160",
        ],
        "movie.mp4",
    );
    let info = probe(&mp4);
    let (v, a) = (&info["streams"][0], &info["streams"][1]);
    assert_eq!(v["codec_name"], "h264");
    assert_eq!(v["width"], 3840);
    assert_eq!(v["height"], 2160);
    assert_eq!(v["avg_frame_rate"], "60/1");
    assert_eq!(
        v["nb_frames"],
        (timeline.total_duration_ms * 60).div_ceil(1000).to_string()
    );
    assert_eq!(a["codec_name"], "aac");
    assert_eq!(a["channels"], 2);
    assert_eq!(a["sample_rate"], "48000");
    assert!((duration(v) - seconds).abs() <= 1. / 60.);
    assert!((duration(a) - seconds).abs() <= 1024. / 48000.);
    eprintln!(
        "MP4 3840x2160 H.264 60fps {}s, 48kHz stereo AAC {}s (timeline {seconds}s)",
        duration(v),
        duration(a)
    );
    check_matte_and_edges(
        &frame(&mp4, 50, 3840, 2160),
        &reference(&timeline, &root, 50 * 1000 / 60),
    );
}
