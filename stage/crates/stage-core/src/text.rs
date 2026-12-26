//! Beat-local reveal windows shared by the picture and voice tracks.
use fontdue::{Font, FontSettings};
use serde_json::Value;
use std::sync::OnceLock;

#[derive(Debug, Clone, PartialEq)]
pub struct Letter {
    pub ch: char,
    pub start_ms: u64,
    pub end_ms: u64,
    pub color: String,
    shake: bool,
    wave: bool,
}

impl Letter {
    /// Offsets are measured in logical pixels, independently of display scale.
    pub fn offset(&self, index: usize, time_ms: u64) -> [i32; 2] {
        const SHAKE: [[i32; 2]; 8] = [
            [1, 0],
            [-1, 1],
            [0, -1],
            [1, 1],
            [-1, 0],
            [1, -1],
            [0, 1],
            [-1, -1],
        ];
        const WAVE: [i32; 8] = [0, -1, -1, -1, 0, 1, 1, 1];
        let mut delta = [0, 0];
        if self.shake {
            delta = SHAKE[((time_ms / 35) as usize + index * 3) % SHAKE.len()];
        }
        if self.wave {
            delta[1] += WAVE[((time_ms / 85) as usize + index) % WAVE.len()];
        }
        delta
    }
}

fn weight(ch: char) -> u64 {
    match ch {
        '，' | ',' | '、' | '；' | ';' | '：' | ':' => 4,
        '。' | '.' | '！' | '!' | '？' | '?' | '…' | '—' => 6,
        _ => 2,
    }
}

/// Partition a single text budget using cumulative weights. Explicit pauses
/// shift subsequent windows verbatim. The compiled end may be an interruption,
/// so consumers stop there without compressing the remaining syllables.
pub fn letters(event: &Value) -> Vec<Letter> {
    let Some(spans) = event["rich_text_spans"].as_array() else {
        return vec![];
    };
    fn text(span: &Value) -> std::str::Chars<'_> {
        span["text"].as_str().unwrap_or_default().chars()
    }
    let mut count = 0;
    let mut total = 0;
    for ch in spans.iter().flat_map(text) {
        count += 1u64;
        total += weight(ch);
    }
    // The compiler preserves cps and the original spans on interrupted lines,
    // but only the actual end_ms. Recover just the uninterrupted text budget.
    let budget = (count * 1000).div_ceil(event["cps"].as_u64().expect("compiled say cps"));
    let mut base = event["start_ms"].as_u64().unwrap_or_default();
    let boundary = |prefix: u64| (prefix as u128 * budget as u128 / total as u128) as u64;
    let mut prefix = 0;
    let mut result = Vec::with_capacity(count as usize);
    for span in spans {
        if span["type"] == "pause" {
            base += span["duration_ms"].as_u64().expect("compiled pause");
            continue;
        }
        let has = |name: &str| {
            span["effects"]
                .as_array()
                .is_some_and(|fx| fx.iter().any(|v| v == name))
        };
        let shake = event["box_style"] == "shout" || has("shake");
        let wave = has("wave");
        for ch in text(span) {
            let start_ms = base + boundary(prefix);
            prefix += weight(ch);
            result.push(Letter {
                ch,
                start_ms,
                end_ms: base + boundary(prefix),
                color: span["color"].as_str().unwrap_or_default().into(),
                shake,
                wave,
            });
        }
    }
    result
}

pub fn color(name: &str) -> [u8; 4] {
    match name {
        "gold" => [255, 209, 95, 255],
        "red" => [255, 108, 115, 255],
        "cyan" => [92, 229, 230, 255],
        "muted" => [163, 174, 198, 255],
        _ => [255, 247, 228, 255],
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Glyph {
    pub width: i32,
    /// Row-major coverage of a 12px-high cell, always zero or 255.
    pub mask: Vec<u8>,
}

pub struct PixelFont(Font);

impl PixelFont {
    /// Load a 12px outline pixel font (TTF or OTF) from caller-owned bytes.
    pub fn from_bytes(data: &[u8]) -> Result<Self, &'static str> {
        Font::from_bytes(
            data,
            FontSettings {
                scale: 12.0,
                load_substitutions: false,
                ..Default::default()
            },
        )
        .map(Self)
    }

    pub fn glyph(&self, c: char) -> Glyph {
        if !self.0.has_glyph(c) {
            let mut mask = vec![0; 144];
            for i in 1..11 {
                for at in [12 + i, 120 + i, 12 * i + 1, 12 * i + 10] {
                    mask[at] = 255;
                }
            }
            return Glyph { width: 12, mask };
        }
        let (m, bitmap) = self.0.rasterize(c, 12.0);
        let width = if m.advance_width <= 6.0 { 6 } else { 12 };
        let top = 10 - m.ymin - m.height as i32;
        let mut mask = vec![0; (12 * width) as usize];
        for (i, alpha) in bitmap.iter().enumerate() {
            let x = m.xmin + (i % m.width) as i32;
            let y = top + (i / m.width) as i32;
            if *alpha >= 128 && (0..width).contains(&x) && (0..12).contains(&y) {
                mask[(y * width + x) as usize] = 255;
            }
        }
        Glyph { width, mask }
    }
}

pub fn glyph(c: char) -> Glyph {
    static FONT: OnceLock<PixelFont> = OnceLock::new();
    FONT.get_or_init(|| {
        PixelFont::from_bytes(include_bytes!(
            "../../../assets/fusion-pixel-12px-monospaced-zh_hans.ttf"
        ))
        .expect("bundled font")
    })
    .glyph(c)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn cumulative_rounding_and_interruptions() {
        let mut say = json!({"start_ms":53,"end_ms":948,"cps":7,"rich_text_spans":[
            {"type":"text","text":"一，二","effects":[],"color":null},
            {"type":"pause","duration_ms":180},
            {"type":"text","text":"三！","effects":["shake","wave"],"color":"cyan"}
        ]});
        let plan = letters(&say);
        let len = |i: usize| plan[i].end_ms - plan[i].start_ms;
        assert_eq!(plan.len(), 5);
        assert_eq!(plan[0].start_ms, 53);
        assert!(len(0) < len(1) && len(1) < len(4));
        assert_eq!(plan[3].start_ms - plan[2].end_ms, 180);
        assert_eq!(plan[4].end_ms, say["end_ms"]);
        assert_eq!(plan[3].color, "cyan");
        assert!(plan[3].shake && plan[3].wave);
        say["end_ms"] = json!(490);
        assert_eq!(letters(&say), plan);
        assert_eq!(plan.iter().filter(|l| l.start_ms < 490).count(), 3);
    }

    #[test]
    fn motion_uses_discrete_steps() {
        let mut say = json!({"start_ms":0,"cps":10,"rich_text_spans":[
            {"type":"text","text":"A","effects":["shake"]},
            {"type":"text","text":"B","effects":["wave"]},
            {"type":"text","text":"C","effects":[]}
        ]});
        let plan = letters(&say);
        assert_ne!(plan[0].offset(0, 0), plan[0].offset(0, 35));
        assert_ne!(plan[1].offset(1, 0), plan[1].offset(1, 340));
        for t in 0..1000 {
            assert_eq!(plan[2].offset(2, t), [0, 0]);
            for (i, l) in plan.iter().enumerate() {
                assert!(l.offset(i, t).iter().all(|v| v.abs() <= 1));
            }
        }
        say["box_style"] = json!("shout");
        assert_ne!(letters(&say)[2].offset(2, 0), [0, 0]);
    }

    #[test]
    fn binary_font_cells() {
        for (c, w) in [('明', 12), ('天', 12), ('！', 12), ('g', 6), ('A', 6)] {
            let g = glyph(c);
            assert_eq!(g.width, w);
            assert_eq!(g.mask.len(), (12 * w) as usize);
            assert!(g.mask.contains(&255));
            assert!(g.mask.iter().all(|&v| v == 0 || v == 255));
        }
        assert!(glyph(' ').mask.iter().all(|&v| v == 0));
        assert_ne!(glyph('明'), glyph('天'));
    }
}
