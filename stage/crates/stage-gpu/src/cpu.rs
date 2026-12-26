use super::*;
const BAYER: [i32; 16] = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5];
const BLACK: Color = [0, 0, 0, 255];
fn dim(c: Color, n: i32) -> Color {
    let [r, g, b, _] = c.map(|v| (v as i32 * n / 4) as u8);
    [r, g, b, 255]
}
fn shade(c: &Command, pixels: &[u32], [w, h]: Point, x: i32, y: i32, dst: Color) -> Color {
    let [nx, ny, r, cy] = c.mask;
    let dist = ((x - w / 2) * nx + (y - cy) * ny).abs() / 256;
    if r > 0 && dist >= r {
        return dst;
    }
    let [ox, oy, width, height] = c.rect;
    let (dx, dy) = (x - ox, y - oy);
    let color = c.rgba.to_le_bytes();
    match c.op {
        FILL => color,
        SHADOW => {
            // Flattened ellipse with stepped tips.
            let edge = (2 * dy + 1 - height).abs();
            if (2 * dx + 1 - width).abs() * height + edge * width / 3 <= width * height {
                dim(dst, 2)
            } else {
                dst
            }
        }
        IMAGE | GLYPH => {
            let [base, stride, flip, _] = c.src;
            let u = if flip == 1 { width - 1 - dx } else { dx } / c.scale;
            let index = (base + dy / c.scale * stride + u) as usize;
            let [r, g, b, a] = pixels[index].to_le_bytes();
            if c.op == GLYPH {
                return if a >= 128 || (c.mode == 1 && dx > 0 && pixels[index - 1] >> 24 >= 128) {
                    color
                } else {
                    dst
                };
            }
            if a == 0 {
                return dst;
            }
            let gray = ((77 * r as i32 + 150 * g as i32 + 29 * b as i32) / 256) as u8;
            let src = match c.mode {
                1 => [gray; 3],
                2 => [255; 3],
                3 => [0; 3],
                _ => [r, g, b],
            };
            let mut out = dst;
            for i in 0..3 {
                out[i] = ((src[i] as i32 * a as i32 + dst[i] as i32 * (255 - a as i32) + 127) / 255)
                    as u8;
            }
            out
        }
        DIM if c.mode == 1 => {
            if BAYER[((y % 4) * 4 + x % 4) as usize] < 4 * c.scale {
                dim(dst, 1)
            } else {
                dst
            }
        }
        DIM => dim(dst, 4 - c.scale),
        SLASH => {
            if dist >= r - 2 {
                color
            } else if (x + 2 * y + c.mode) % 17 < 5 {
                dim(color, 3)
            } else {
                dim(color, 2)
            }
        }
        FADE => dim(dst, 4 - ((c.mode + 63) / 64)),
        IRIS => {
            let x = (x - w / 2) / 2;
            let y = (y - h / 2) / 2;
            let radius = (w + h) * (256 - c.mode) / 1024;
            if x * x + y * y >= radius * radius {
                BLACK
            } else {
                dst
            }
        }
        CURTAIN => {
            if x % 16 < c.mode / 16 {
                BLACK
            } else {
                dst
            }
        }
        _ => dst,
    }
}
pub fn render(size: Point, scale: u32, commands: &[Command], pixels: &[u32]) -> Vec<u8> {
    let [w, h] = size;
    let mut canvas = vec![BLACK; (w * h) as usize];
    for c in commands {
        let [x, y, rw, rh] = c.rect;
        let [l, t, cw, ch] = c.clip;
        for v in y.max(t).max(0)..(y + rh).min(t + ch).min(h) {
            for u in x.max(l).max(0)..(x + rw).min(l + cw).min(w) {
                let dst = &mut canvas[(v * w + u) as usize];
                *dst = shade(c, pixels, size, u, v, *dst);
            }
        }
    }
    let mut out = Vec::with_capacity(canvas.len() * 4 * scale as usize * scale as usize);
    for row in canvas.chunks_exact(w as usize) {
        for _ in 0..scale {
            for color in row {
                for _ in 0..scale {
                    out.extend_from_slice(color)
                }
            }
        }
    }
    out
}
