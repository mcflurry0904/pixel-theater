//! In-memory bridge. The host supplies bytes and owns the presentation clock.
use anyhow::{Context, Result};
use stage_audio::{Mixer, RATE};
use stage_core::{list, Timeline};
use stage_gpu::{Cpu, FrameRenderer};
use std::{cell::RefCell, collections::BTreeMap};
use wasm_bindgen::prelude::*;

type Files = BTreeMap<String, Option<Vec<u8>>>;
type Export<T> = Result<T, String>;

struct Player {
    timeline: Timeline,
    files: Files,
    renderer: Cpu,
}

thread_local! {
    static PLAYER: RefCell<Option<Player>> = const { RefCell::new(None) };
}

fn with_player<T>(run: impl FnOnce(&mut Player) -> Result<T>) -> Export<T> {
    PLAYER.with_borrow_mut(|slot| {
        let player = slot.as_mut().ok_or("load a timeline first")?;
        run(player).map_err(|e| format!("{e:#}"))
    })
}

fn read(files: &Files, path: &str) -> Result<Vec<u8>> {
    files
        .get(path)
        .and_then(Option::as_ref)
        .cloned()
        .with_context(|| format!("missing asset {path}"))
}

/// Load only compiled data. A successful replacement drops every old cache.
#[wasm_bindgen]
pub fn load_timeline(json: &str) -> Export<()> {
    let timeline = Timeline::load(json).map_err(|e| format!("{e:#}"))?;
    let mut files = Files::new();
    for (id, asset) in timeline.data["assets"].as_object().into_iter().flatten() {
        let mut add = |v: &serde_json::Value| {
            if let Some(path) = v.as_str() {
                files.insert(timeline.path(id, path), None);
            }
        };
        add(&asset["path"]);
        for (_, state) in asset["states"].as_object().into_iter().flatten() {
            add(&state["path"]);
            for path in list(&state["paths"]) {
                add(path);
            }
        }
    }
    PLAYER.set(Some(Player {
        timeline,
        files,
        renderer: Cpu::default(),
    }));
    Ok(())
}

/// Distinct media keys relative to the cartridge's base URL.
#[wasm_bindgen]
pub fn asset_paths() -> Export<Vec<String>> {
    with_player(|p| Ok(p.files.keys().cloned().collect()))
}

#[wasm_bindgen]
pub fn set_asset(path: &str, bytes: Vec<u8>) -> Export<()> {
    with_player(|p| {
        let entry = p
            .files
            .get_mut(path)
            .with_context(|| format!("undeclared asset {path}"))?;
        if entry.replace(bytes).is_some() {
            p.renderer = Cpu::default();
        }
        Ok(())
    })
}

#[wasm_bindgen]
pub fn duration_ms() -> Export<u32> {
    with_player(|p| Ok(p.timeline.total_duration_ms.try_into()?))
}

#[wasm_bindgen]
pub fn frame_size() -> Export<Vec<u32>> {
    with_player(|p| Ok(p.timeline.size.map(|v| v as u32).to_vec()))
}

/// Tightly packed RGBA8, one texel per logical pixel.
#[wasm_bindgen]
pub fn render_frame_at(t_ms: u32) -> Export<Vec<u8>> {
    with_player(|p| {
        let frame = p.timeline.at(u64::from(t_ms));
        p.renderer
            .render(&frame, 1, &mut |path| read(&p.files, path))
    })
}

#[wasm_bindgen]
pub fn sample_rate() -> u32 {
    RATE
}

/// Interleaved left/right floating-point samples.
#[wasm_bindgen]
pub fn render_audio_pcm() -> Export<Vec<f32>> {
    with_player(|p| {
        Ok(Mixer::new(&p.timeline, |path| read(&p.files, path))?
            .pcm()
            .into_flattened())
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::io::Cursor;

    fn load() {
        let data = json!({
            "version":"0.1.1",
            "stage":{"logical_canvas":[8,6],"dialogue_box":{"layout":"bottom_overlay_safe","safe_height":2}},
            "asset_packs":[{"pack_id":"p","manifest":"frames/manifest.json"}],
            "assets":{
                "p:bg":{"kind":"background","logical_size":[8,6],"path":"a.png"},
                "p:pair":{"states":{"idle":{"paths":["a.png","b.png"]},"jump":{"path":"c.png"}}},
                "p:tone":{"source_type":"file","path":"d.ogg"}
            },
            "scenes":[{"background":"p:bg","beats":[{"initial":{"entities":{}},
                "events":[],"duration_ms":10}]}]
        });
        load_timeline(&data.to_string()).unwrap();
    }

    #[test]
    fn preload_only_declared_paths_and_reset_on_load() {
        load();
        assert_eq!(
            asset_paths().unwrap(),
            [
                "frames/a.png",
                "frames/b.png",
                "frames/c.png",
                "frames/d.ogg"
            ]
        );
        assert!(set_asset("other.png", vec![]).is_err());
        assert!(render_frame_at(0).is_err());
        assert_eq!(frame_size().unwrap(), [8, 6]);
        for color in [[231, 125, 57, 255], [16, 25, 99, 255]] {
            let mut png = Cursor::new(Vec::new());
            image::RgbaImage::from_pixel(8, 6, image::Rgba(color))
                .write_to(&mut png, image::ImageFormat::Png)
                .unwrap();
            set_asset("frames/a.png", png.into_inner()).unwrap();
            assert_eq!(render_frame_at(2).unwrap(), color.repeat(48));
        }
        load();
        assert!(render_frame_at(0).is_err());
    }

    #[test]
    fn duration_drives_stereo_count_and_silent_timeline() {
        load();
        assert!(load_timeline("[").is_err());
        assert_eq!(duration_ms().unwrap(), 10);
        assert_eq!(sample_rate(), 48_000);
        assert_eq!(render_audio_pcm().unwrap(), vec![0.; 960]);
    }
}
