use stage_core::{text, Layer, Timeline};
use stage_gpu::{Cpu, FrameRenderer, Renderer};
use std::{fs, path::Path, process::Command};

const FIXTURE: &str = include_str!("../../../fixtures/timeline.json");

#[test]
fn compiled_fixture_and_repository_boundaries() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .unwrap();
    if !root.join("protocol/simulator.py").exists() {
        return;
    }
    let status=Command::new("python3").current_dir(root).args(["-B","-c",r#"
from pathlib import Path
import json, subprocess, sys
from protocol._hygiene import _coupling
stage = Path("stage")
compiled = subprocess.check_output([sys.executable,"-B","-m","protocol","compile","stage/fixtures/show.json"])
assert json.loads(compiled) == json.loads((stage/"fixtures/timeline.json").read_bytes())
assert (stage/"fixtures/sound/manifest.json").read_bytes() == Path("protocol/examples/builtin_apu/manifest.json").read_bytes()
blocked = _coupling(stage)
for f in stage.rglob("*"):
    if not f.is_file() or "target" in f.parts or "pkg" in f.parts or f.suffix in {".png",".ttf"}:
        continue
    body=f.read_text("utf-8-sig")
    assert not blocked.search(body), f
    if f.suffix==".rs" and not {"stage-wasm","stage-cli"}.intersection(f.parts):
        assert not any(token in body for token in ("web_sys","js_sys","wasm_bindgen")), f
if Path(".git").exists():
    def git(*args):
        return subprocess.check_output(["git",*args],text=True).strip()
    assert git("branch","--show-current")=="main"
    assert not git("status","--porcelain","--",".",":(exclude)stage")
"#]).status().unwrap();
    assert!(status.success());
}

#[test]
fn real_frame_colors_motion_and_interruption() {
    let t = Timeline::load(FIXTURE).unwrap();
    let mut cpu = Cpu::default();
    let mut renderer = Renderer::new();
    let mut read = |path: &str| {
        Ok(fs::read(
            Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../../fixtures")
                .join(path),
        )?)
    };
    for time in [800, 1640, 1720, 1950, 2500, 3300, 3720] {
        let frame = t.at(time);
        let rgba = cpu.render(&frame, 1, &mut read).unwrap();
        let gpu = renderer.render(&frame, 1, &mut read).unwrap();
        assert_eq!(
            rgba.iter().zip(&gpu).position(|(a, b)| a != b),
            None,
            "{time} ms"
        );
        if time == 800 {
            let text_area = &rgba[150 * 240 * 4..163 * 240 * 4];
            for (i, name) in ["gold", "red", "cyan", "muted"].iter().enumerate() {
                let x = 41 + i * 12;
                let hits = text_area
                    .chunks_exact(240 * 4)
                    .flat_map(|row| row[4 * x..4 * (x + 12)].chunks_exact(4))
                    .filter(|p| *p == text::color(name))
                    .count();
                assert!(hits > 6, "{name}: {hits}");
            }
        }
        if time == 1720 {
            assert!(rgba[..135 * 240 * 4].iter().all(|v| *v == 255));
        }
    }
    let glyph = |time, ch| {
        t.at(time).layers.into_iter().find_map(|l| match l {
            Layer::Glyph { ch: c, at, .. } if ch == c => Some(at),
            _ => None,
        })
    };
    assert_ne!(glyph(800, '红'), glyph(835, '红'));
    assert_ne!(glyph(800, '青'), glyph(1040, '青'));
    assert!(glyph(1099, '金').is_some());
    assert!(glyph(1100, '金').is_none());
    assert!(glyph(1100, '等').is_some());
    assert!(t
        .at(1950)
        .layers
        .iter()
        .any(|l| matches!(l,Layer::Image{scale:3,pic,..} if pic.crop[3]==18)));
}
