use super::*;
use stage_core::{Camera, Picture};
use std::io::Cursor;

fn plan(layers: Vec<Layer>) -> FramePlan {
    FramePlan {
        size: [93, 43],
        canvas: [93, 43],
        time_ms: 0,
        beat: 0,
        local_ms: 0,
        actors: Vec::new(),
        camera: Camera {
            origin: [0, 0],
            zoom: 1,
        },
        layers,
    }
}
fn read(_: &str) -> Result<Vec<u8>> {
    let mut bytes = Cursor::new(Vec::new());
    image::RgbaImage::from_fn(11, 13, |x, y| {
        image::Rgba([x as u8 * 21, y as u8 * 11, 255, ((x + y) % 3 * 127) as u8])
    })
    .write_to(&mut bytes, image::ImageFormat::Png)?;
    Ok(bytes.into_inner())
}

#[test]
fn flat_fill_and_exact_nearest_neighbor() {
    let white = [244, 221, 198, 255];
    let p = plan(vec![Layer::Rect([0, 0, 93, 43], white)]);
    let pcm = Cpu::default().render(&p, 3, &mut read).unwrap();
    assert_eq!(pcm.len(), 93 * 43 * 9 * 4);
    assert!(pcm.as_chunks::<4>().0.iter().all(|c| c == &white));
}

#[test]
fn bayer_is_exactly_four_by_four() {
    let mut cpu = Cpu::default();
    for level in 0..4 {
        let p = plan(vec![
            Layer::Rect([0, 0, 93, 43], [255; 4]),
            Layer::Dim {
                level,
                dither: true,
            },
        ]);
        let bytes = cpu.render(&p, 1, &mut read).unwrap();
        let count = (0..16)
            .filter(|i| bytes[(i / 4 * 93 + i % 4) * 4] == 63)
            .count();
        assert_eq!(count, level as usize * 4);
    }
}
#[test]
#[cfg(not(target_arch = "wasm32"))]
fn shader_matches_reference() {
    let mut gpu = match Gpu::new() {
        Err(e) if std::env::var_os("STAGE_REQUIRE_GPU").is_none() => {
            eprintln!("No adapter: {e:#}");
            return;
        }
        other => other.unwrap(),
    };
    eprintln!("{}", gpu.adapter());
    let mut cpu = Cpu::default();
    let mut layers = vec![
        Layer::Rect([0, 0, 93, 43], [204, 218, 255, 255]),
        Layer::Shadow([15, 26, 19, 4]),
    ];
    for (i, filter) in ["none", "grayscale", "silhouette", "flash_white"]
        .into_iter()
        .enumerate()
    {
        layers.push(Layer::Image {
            pic: Picture {
                path: "x".into(),
                crop: [1, 2, 8, 10],
                anchor: [0, 0],
                frame: 0,
            },
            at: [i as i32 * 22 - 3, 4],
            scale: 3,
            left: i % 2 == 0,
            filter: filter.into(),
        });
    }
    for effect in [
        Layer::Dim {
            level: 3,
            dither: true,
        },
        Layer::Dim {
            level: 1,
            dither: false,
        },
        Layer::Slash {
            normal: [80, 240],
            radius: 17,
            phase: 4,
            accent: [245, 86, 112, 255],
        },
        Layer::Transition {
            kind: "iris_wipe".into(),
            coverage: 143,
        },
        Layer::Transition {
            kind: "pixel_curtain".into(),
            coverage: 144,
        },
        Layer::Transition {
            kind: "stepped_fade".into(),
            coverage: 89,
        },
    ] {
        let mut frame = plan(layers.clone());
        frame.layers.push(effect);
        frame.layers.push(Layer::Glyph {
            ch: '舞',
            at: [47, 4],
            scale: 2,
            tint: text::color("cyan"),
            bold: true,
        });
        for scale in [1, 3] {
            let expected = cpu.render(&frame, scale, &mut read).unwrap();
            let got = gpu.render(&frame, scale, &mut read).unwrap();
            assert_eq!(got.len(), expected.len());
            assert_eq!(
                got.iter().zip(expected).position(|(a, b)| *a != b),
                None,
                "{:?} at {scale}x",
                frame.layers.last()
            );
        }
    }
}
