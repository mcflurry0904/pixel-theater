//! Compile the frame's ordered layers to integer draw commands shared by
//! the reference rasterizer and the logical-resolution compute shader.
mod cpu;
#[cfg(not(target_arch = "wasm32"))]
mod device;
use anyhow::{ensure, Context, Result};
use stage_core::{text, Color, FramePlan, Layer, Point, Rect};
use std::collections::HashMap;

pub type ReadAsset<'a> = dyn FnMut(&str) -> Result<Vec<u8>> + 'a;
pub trait FrameRenderer {
    fn render(&mut self, plan: &FramePlan, scale: u32, read: &mut ReadAsset<'_>)
        -> Result<Vec<u8>>;
    fn adapter(&self) -> &str;
}

#[derive(Default)]
pub struct Cpu {
    cache: Cache,
}
#[derive(Default)]
struct Cache {
    pixels: Vec<u32>,
    images: HashMap<String, (i32, i32, i32)>,
    glyphs: HashMap<char, (i32, i32)>,
}
#[cfg(not(target_arch = "wasm32"))]
pub struct Gpu {
    cache: Cache,
    device: device::Device,
}
#[cfg(not(target_arch = "wasm32"))]
impl Gpu {
    pub fn new() -> Result<Self> {
        Ok(Self {
            cache: Cache::default(),
            device: device::Device::new()?,
        })
    }
}
pub struct Renderer(Box<dyn FrameRenderer>);
impl Default for Renderer {
    fn default() -> Self {
        Self::new()
    }
}
impl Renderer {
    pub fn new() -> Self {
        #[cfg(not(target_arch = "wasm32"))]
        match Gpu::new() {
            Ok(gpu) => return Self(Box::new(gpu)),
            Err(err) => eprintln!("wgpu unavailable ({err:#}), using CPU"),
        }
        Self(Box::<Cpu>::default())
    }
}
impl FrameRenderer for Renderer {
    fn render(&mut self, p: &FramePlan, scale: u32, read: &mut ReadAsset<'_>) -> Result<Vec<u8>> {
        self.0.render(p, scale, read)
    }
    fn adapter(&self) -> &str {
        self.0.adapter()
    }
}
impl FrameRenderer for Cpu {
    fn render(&mut self, p: &FramePlan, scale: u32, read: &mut ReadAsset<'_>) -> Result<Vec<u8>> {
        let commands = self.cache.prepare(p, scale, read)?;
        Ok(cpu::render(p.size, scale, &commands, &self.cache.pixels))
    }
    fn adapter(&self) -> &str {
        "CPU reference"
    }
}
#[cfg(not(target_arch = "wasm32"))]
impl FrameRenderer for Gpu {
    fn render(&mut self, p: &FramePlan, scale: u32, read: &mut ReadAsset<'_>) -> Result<Vec<u8>> {
        let commands = self.cache.prepare(p, scale, read)?;
        self.device
            .render(p.size, scale, &commands, &self.cache.pixels)
    }
    fn adapter(&self) -> &str {
        &self.device.name
    }
}

// Keep in sync with pass1.wgsl. Each member is one aligned vec4<i32>.
#[repr(C)]
#[derive(Clone, Copy, Default, bytemuck::Pod, bytemuck::Zeroable)]
struct Command {
    op: i32,
    rgba: i32,
    scale: i32,
    mode: i32,
    rect: Rect,
    clip: Rect,
    src: [i32; 4],  // first source texel, stride, flip, reserved
    mask: [i32; 4], // signed normal, half width, center y
}
const FILL: i32 = 0;
const IMAGE: i32 = 1;
const GLYPH: i32 = 2;
const SHADOW: i32 = 3;
const DIM: i32 = 4;
const SLASH: i32 = 5;
const FADE: i32 = 6;
const IRIS: i32 = 7;
const CURTAIN: i32 = 8;
impl Cache {
    fn prepare(
        &mut self,
        p: &FramePlan,
        scale: u32,
        read: &mut ReadAsset<'_>,
    ) -> Result<Vec<Command>> {
        let [w, h] = p.size;
        ensure!(
            scale > 0 && w > 0 && h > 0 && w.max(h) as u64 * scale as u64 <= 16384,
            "invalid output dimensions"
        );
        if self.pixels.is_empty() {
            self.pixels.push(0);
        }
        let mut clip = [0, 0, w, h];
        let mut mask = [0; 4];
        let mut out = Vec::with_capacity(p.layers.len() + 1);
        out.push(Command {
            rect: clip,
            clip,
            rgba: i32::from_le_bytes([0, 0, 0, 255]),
            ..Command::default()
        });
        for layer in &p.layers {
            let mut cmd = Command {
                clip,
                mask,
                rect: clip,
                scale: 1,
                ..Command::default()
            };
            match layer {
                Layer::Clip(c) => {
                    clip = *c;
                    mask = [0; 4];
                    continue;
                }
                Layer::Rect(rect, c) => {
                    cmd.rect = *rect;
                    cmd.rgba = i32::from_le_bytes(*c);
                }
                Layer::Shadow(rect) => {
                    cmd.op = SHADOW;
                    cmd.rect = *rect;
                }
                Layer::Image {
                    pic,
                    at: [x, y],
                    scale,
                    left,
                    filter,
                } => {
                    if !self.images.contains_key(&pic.path) {
                        let bytes = read(&pic.path).with_context(|| pic.path.clone())?;
                        let data = image::load_from_memory(&bytes)
                            .with_context(|| pic.path.clone())?
                            .into_rgba8();
                        self.images.insert(
                            pic.path.clone(),
                            (
                                self.pixels.len() as i32,
                                data.width() as i32,
                                data.height() as i32,
                            ),
                        );
                        self.pixels
                            .extend(data.pixels().map(|v| u32::from_le_bytes(v.0)));
                    }
                    let (base, stride, height) = self.images[&pic.path];
                    let [u, v, width, height_px] = pic.crop;
                    ensure!(
                        u >= 0 && v >= 0 && u + width <= stride && v + height_px <= height,
                        "crop outside {}",
                        pic.path
                    );
                    cmd.op = IMAGE;
                    cmd.src = [base + v * stride + u, stride, i32::from(*left), 0];
                    cmd.scale = *scale;
                    cmd.rect = [*x, *y, width * scale, height_px * scale];
                    cmd.mode = match filter.as_str() {
                        "grayscale" => 1,
                        "flash_white" => 2,
                        "silhouette" => 3,
                        _ => 0,
                    };
                }
                Layer::Glyph {
                    ch,
                    at: [x, y],
                    scale,
                    tint,
                    bold,
                } => {
                    let &(base, width) = &*self.glyphs.entry(*ch).or_insert_with(|| {
                        let glyph = text::glyph(*ch);
                        let base = self.pixels.len() as i32;
                        self.pixels
                            .extend(glyph.mask.into_iter().map(|a| u32::from(a) << 24));
                        (base, glyph.width)
                    });
                    cmd.op = GLYPH;
                    cmd.scale = *scale;
                    cmd.src = [base, width, 0, 0];
                    cmd.mode = i32::from(*bold);
                    cmd.rect = [*x, *y, width * scale, 12 * scale];
                    cmd.rgba = i32::from_le_bytes([10, 10, 24, 255]);
                    let mut shadow = cmd;
                    shadow.rect[0] += 1;
                    shadow.rect[1] += 1;
                    out.push(shadow);
                    cmd.rgba = i32::from_le_bytes(*tint);
                }
                Layer::Dim { dither, level } => {
                    cmd.op = DIM;
                    cmd.mode = i32::from(*dither);
                    cmd.scale = *level;
                }
                Layer::Slash {
                    normal: [nx, ny],
                    radius,
                    phase,
                    accent,
                } => {
                    mask = [*nx, *ny, *radius, p.canvas[1] / 2];
                    cmd.mask = mask;
                    cmd.op = SLASH;
                    cmd.rgba = i32::from_le_bytes(*accent);
                    cmd.mode = *phase;
                }
                Layer::Transition { kind, coverage } => {
                    cmd.op = match kind.as_str() {
                        "iris_wipe" => IRIS,
                        "pixel_curtain" => CURTAIN,
                        _ => FADE,
                    };
                    cmd.mode = *coverage;
                }
            }
            out.push(cmd);
        }
        Ok(out)
    }
}

#[cfg(test)]
mod tests;
