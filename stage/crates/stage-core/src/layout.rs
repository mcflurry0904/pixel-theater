use super::*;
use text::{color, glyph};
const INK: Color = [15, 17, 36, 255];
const PANEL: Color = [30, 34, 60, 255];
pub type Rect = [i32; 4]; // x, y, width, height

#[derive(Clone, Debug, PartialEq)]
pub enum Layer {
    Rect(Rect, Color),
    Shadow(Rect),
    Image {
        pic: Picture,
        at: Point,
        scale: i32,
        left: bool,
        filter: String,
    },
    Glyph {
        ch: char,
        at: Point,
        scale: i32,
        tint: Color,
        bold: bool,
    },
    Dim {
        dither: bool,
        level: i32,
    },
    Clip(Rect),
    Slash {
        normal: Point,
        radius: i32,
        phase: i32,
        accent: Color,
    },
    Transition {
        kind: String,
        coverage: i32,
    },
}

impl FramePlan {
    fn rect(&mut self, r: Rect, c: Color) {
        self.layers.push(Layer::Rect(r, c))
    }
    fn clip(&mut self, [w, h]: Point) {
        self.layers.push(Layer::Clip([0, 0, w, h]))
    }
    fn panel(&mut self, [x, y, w, h]: Rect, c: Color) {
        for (i, tint) in [INK, c, INK, PANEL].into_iter().enumerate() {
            let d = i as i32;
            self.rect([x + d, y + d, w - 2 * d, h - 2 * d], tint);
        }
    }
    fn image(&mut self, pic: Picture, at: Point, scale: i32, left: bool, filter: &str) {
        self.layers.push(Layer::Image {
            pic,
            at,
            scale,
            left,
            filter: filter.into(),
        });
    }
    fn label(&mut self, text: &str, [mut x, y]: Point, scale: i32, tint: Color, center: bool) {
        if center {
            x -= text.chars().map(|c| glyph(c).width).sum::<i32>() * scale / 2;
        }
        for ch in text.chars() {
            self.layers.push(Layer::Glyph {
                ch,
                at: [x, y],
                scale,
                tint,
                bold: scale > 1,
            });
            x += glyph(ch).width * scale;
        }
    }
    fn emote(&mut self, symbol: &str, [x, y]: Point, z: i32) {
        // Eight-column icons for effects without a reliable text glyph.
        let (bits, tint): ([u8; 8], _) = match symbol {
            "sweat" => (
                [0x08, 0x18, 0x38, 0x3c, 0x5c, 0x5e, 0x7e, 0x3c],
                color("cyan"),
            ),
            "vein" => ([0x24, 0x24, 0xe7, 0, 0, 0xe7, 0x24, 0x24], color("red")),
            "cloud" => ([0x18, 0x3c, 0x7e, 0xff, 0xff, 0x7e, 0x10, 0x20], color("")),
            "ellipsis" => ([0, 0, 0, 0, 0xdb, 0xdb, 0, 0], color("")),
            _ => return self.label(symbol, [x, y], z, color("gold"), true),
        };
        for (shift, col) in [(1, INK), (0, tint)] {
            for (row, b) in bits.iter().enumerate() {
                for i in 0..8 {
                    if b & (128 >> i) != 0 {
                        self.rect(
                            [
                                x + (i - 4) * z + shift,
                                y + (row as i32 + 2) * z + shift,
                                z,
                                z,
                            ],
                            col,
                        );
                    }
                }
            }
        }
    }
    pub(crate) fn transition(&mut self, trans: &Value, coverage: i32) {
        let kind = string(&trans["type"]);
        let [w, h] = self.size;
        match kind {
            "cut" => (),
            "intertitle" => {
                self.rect([0, 0, w, h], [0, 0, 0, 255]);
                self.label(
                    string(&trans["text"]),
                    [w / 2, h / 2 - 6],
                    1,
                    color(""),
                    true,
                )
            }
            _ => self.layers.push(Layer::Transition {
                kind: kind.into(),
                coverage,
            }),
        }
    }
}

impl Timeline {
    pub(crate) fn world(&self, p: &mut FramePlan, background: &str, age: u64, world: &Value) {
        let z = p.camera.zoom;
        let [ox, oy] = p.camera.origin;
        p.clip(self.canvas);
        p.image(
            self.picture(background, None, age),
            [-ox * z, -oy * z],
            z,
            false,
            "none",
        );
        let mut sprites: Vec<_> = p
            .actors
            .iter()
            .map(|a| {
                let pic = self.picture(&a.asset, a.state.as_deref(), a.age_ms);
                let feet = a.position[1] + pic.crop[3] - pic.anchor[1];
                (feet, a.clone(), pic)
            })
            .collect();
        sprites.sort_by_key(|s| s.0);
        let mut emotes = vec![];
        for (_, a, pic) in sprites {
            let [_, _, w, h] = pic.crop;
            let [ax, ay] = pic.anchor;
            let x = (a.position[0] + a.jitter[0] - ox - if a.left { w - ax } else { ax }) * z;
            let y = (a.position[1] + a.jitter[1] - oy - ay) * z;
            if self.data["display"]["contact_shadow"] != false
                && self.data["assets"][&a.asset]["kind"] == "character"
            {
                p.layers.push(Layer::Shadow([
                    x + w * z / 8,
                    y + (h - 1) * z,
                    (w * 3 / 4).max(1) * z,
                    2 * z,
                ]));
            }
            if let Some(symbol) = a.emote {
                emotes.push((symbol, x + w * z / 2, y));
            }
            p.image(pic, [x, y], z, a.left, &a.filter);
        }
        for (symbol, x, y) in emotes {
            p.emote(&symbol, [x, (y - 13 * z).max(0)], z);
        }
        if world["dim_mode"] != "none" && int(&world["dim_level"]) > 0 {
            p.layers.push(Layer::Dim {
                dither: world["dim_mode"] == "dither",
                level: int(&world["dim_level"]),
            });
        }
        p.clip(self.size);
        if self.dock {
            p.panel(
                [0, self.canvas[1], self.size[0], self.box_height],
                color("muted"),
            )
        }
    }

    pub(crate) fn foreground(&self, p: &mut FramePlan, b: &Value) {
        let [w, h] = self.canvas;
        let t = p.local_ms;
        let overlay = &b["initial"]["overlay"];
        if overlay["active"] == true {
            p.clip(self.canvas);
            let mut opened = false;
            let area = match string(&overlay["layout"]) {
                "split_top" => [0, 0, w, h / 2],
                "diagram" => [4, 4, w - 8, h - 8],
                _ => [w / 8, h / 8, w * 3 / 4, h * 3 / 4],
            };
            for track in list(&overlay["tracks"]) {
                let start = ms(&track["at_ms"]);
                if t < start || t >= start + ms(&track["duration_ms"]) {
                    continue;
                }
                if !opened {
                    p.panel(area, color("cyan"));
                    opened = true;
                }
                let center = track["position"].is_null();
                let [x, y] = if center {
                    [area[0] + area[2] / 2, area[1] + area[3] / 2]
                } else {
                    point(&track["position"])
                };
                if let Some(id) = track["asset"].as_str() {
                    let pic = self.picture(id, track["state"].as_str(), t - start);
                    let [ax, ay] = if center {
                        [pic.crop[2] / 2, pic.crop[3] / 2]
                    } else {
                        pic.anchor
                    };
                    p.image(pic, [x - ax, y - ay], 1, false, "none");
                }
                if let Some(text) = track["text"].as_str() {
                    p.label(
                        text,
                        [x, if center { y - 6 } else { y }],
                        1,
                        color(""),
                        center,
                    )
                }
            }
            p.clip(self.size);
        }
        for (i, e) in list(&b["events"])
            .iter()
            .enumerate()
            .filter(|(_, e)| active(e, t))
        {
            match string(&e["type"]) {
                "cut_in" => {
                    let actor = self.subject(p, b, i);
                    self.slash(p, e, actor.as_ref())
                }
                "say" => {
                    let actor = self.subject(p, b, i);
                    self.dialogue(p, e, actor.and_then(|a| a.portrait).as_deref())
                }
                _ => (),
            }
        }
    }

    // Entity IDs can be reused, including within a single millisecond.
    // Keep the subject's last pose before departure for the remainder of its cue.
    fn subject(&self, p: &FramePlan, b: &Value, cue: usize) -> Option<Actor> {
        let events = list(&b["events"]);
        let id = string(&events[cue]["entity"]);
        let departure = events
            .iter()
            .enumerate()
            .skip(cue + 1)
            .take_while(|(_, e)| ms(&e["start_ms"]) <= p.local_ms)
            .find(|(_, e)| e["type"] == "despawn" && e["entity"] == id);
        if let Some((index, exit)) = departure {
            let mut prefix = b.clone();
            prefix["events"].as_array_mut()?.truncate(index);
            return actors(
                &prefix,
                &self.data["assets"],
                ms(&exit["start_ms"]),
                &self.beats[p.beat].ages,
            )
            .into_iter()
            .find(|a| a.id == id);
        }
        p.actors.iter().find(|a| a.id == id).cloned()
    }
    fn slash(&self, p: &mut FramePlan, e: &Value, actor: Option<&Actor>) {
        let [w, h] = self.canvas;
        let dt = p.local_ms - ms(&e["start_ms"]);
        let stop = ms(&e["hitstop_ms"]);
        if dt < stop {
            p.rect([0, 0, w, h], [255; 4]);
            return;
        }
        let t = (dt - stop) as i32;
        let angle = (int(&e["slash_angle"]) % 360) as f64 * std::f64::consts::PI / 180.;
        let normal = [-libm::sin(angle), libm::cos(angle)].map(|n| libm::round(n * 256.) as i32);
        let name = string(&e["palette_accent"]);
        let accent = u32::from_str_radix(name.trim_start_matches('#'), 16).map_or_else(
            |_| color(name),
            |n| [(n >> 16) as u8, (n >> 8) as u8, n as u8, 255],
        );
        p.clip(self.canvas);
        p.layers.push(Layer::Slash {
            normal,
            radius: h * 3 / 10,
            phase: t / 3,
            accent,
        });
        let slide = (110 - t).max(0) * w / 220;
        if let Some(id) = e["portrait_asset"].as_str() {
            let pic = self.picture(id, None, t as u64);
            let pos = [w / 4 - pic.crop[2] / 2 - slide, h / 2 - pic.crop[3] / 2];
            p.image(pic, pos, 1, false, "none");
        } else if let Some(a) = actor {
            let mut pic = self.picture(&a.asset, a.state.as_deref(), a.age_ms);
            pic.crop[3] = (pic.crop[3] + 1) / 2;
            let z = int(&e["crop_scale"]);
            let pos = [
                w / 4 - pic.crop[2] * z / 2 - slide,
                h / 2 - pic.crop[3] * z / 2,
            ];
            p.image(pic, pos, z, a.left, &a.filter);
        }
        let text = string(&e["shout_text"]);
        let scale = (w / 2 / (text.chars().count() as i32 * 12).max(1)).clamp(2, 3);
        p.label(
            text,
            [w * 2 / 3 + slide, h / 2 - scale * 6],
            scale,
            color(""),
            true,
        );
        p.clip(self.size);
    }
    fn dialogue(&self, p: &mut FramePlan, e: &Value, portrait: Option<&str>) {
        let [w, h] = self.size;
        let top = h - self.box_height;
        let accent = color(match string(&e["box_style"]) {
            "highlight" => "gold",
            "shout" => "red",
            _ => "cyan",
        });
        p.layers.push(Layer::Clip([0, top, w, self.box_height]));
        p.panel([0, top, w, self.box_height], accent);
        let mut left = 6;
        if let Some(id) = portrait {
            let pic = self.picture(
                id,
                e["portrait_state"].as_str(),
                p.local_ms - ms(&e["start_ms"]),
            );
            let y = top + (self.box_height - 32) / 2;
            p.layers
                .push(Layer::Clip([5, y.max(top), 32, 32.min(self.box_height)]));
            p.image(pic, [5, y], 1, false, "none");
            left = 41;
            p.layers.push(Layer::Clip([0, top, w, self.box_height]));
        }
        // A short safe area shares one row between the name and text.
        let inline = self.box_height < 30;
        let mut first_y = if inline {
            top + (self.box_height - 12) / 2
        } else {
            top + 4
        };
        if let Some(name) = e["speaker_name"].as_str() {
            let width = name.chars().map(|c| glyph(c).width).sum::<i32>();
            let y = if inline { first_y } else { top + 2 };
            p.rect([left - 2, y, width + 5, 12], INK);
            p.label(name, [left, y], 1, accent, false);
            if inline {
                left += width + 6;
            } else {
                first_y = top + 15;
            }
        }
        let mut x = left;
        let mut row = 0;
        let mut letters = vec![];
        for (i, l) in text::letters(e).into_iter().enumerate() {
            if l.start_ms > p.local_ms {
                break;
            }
            let advance = glyph(l.ch).width;
            if x + advance > w - 4 || l.ch == '\n' {
                x = left;
                row += 1;
            }
            if l.ch == '\n' {
                continue;
            }
            letters.push((i, l, x, row));
            x += advance;
        }
        // Scroll whole rows before applying per-character motion.
        let rows = 1 + (h - first_y - 15).max(0) / 13;
        let first_row = (row + 1 - rows).max(0);
        for (i, l, x, line) in letters {
            if line >= first_row {
                let [dx, dy] = l.offset(i, p.local_ms);
                p.layers.push(Layer::Glyph {
                    ch: l.ch,
                    at: [x + dx, first_y + (line - first_row) * 13 + dy],
                    scale: 1,
                    tint: color(&l.color),
                    bold: false,
                })
            }
        }
        p.clip(self.size);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn sample(layout: Value, text: &str, extra: Vec<Value>) -> FramePlan {
        let mut events = vec![
            json!({"id":"line","type":"say","entity":"a","speaker_name":"名","start_ms":0,
            "end_ms":1000,"cps":12,"rich_text_spans":[{"type":"text","text":text}]}),
        ];
        events.extend(extra);
        let data = json!({
          "stage":{"logical_canvas":[240,135],"dialogue_box":layout},
          "assets":{"a:portrait":{"logical_size":[32,32],"path":"portrait.png"},"a:other":{"logical_size":[32,32],"path":"other.png"}},
          "scenes":[{"beats":[{"initial":{"entities":{"a":{"id":"a","portrait":"a:portrait"}}},
             "duration_ms":1000, "events":events}]}]
        });
        Timeline::load(&data.to_string()).unwrap().at(900)
    }
    #[test]
    fn name_and_visible_rows_stay_separate() {
        let safe = json!({"layout":"bottom_overlay_safe","safe_height":24});
        for (layout, expected) in [(safe, "名丙"), (json!({"layout":"bottom_dock"}), "名乙丙")]
        {
            let frame = sample(layout, "甲\n乙\n丙", vec![]);
            let words: Vec<_> = frame
                .layers
                .iter()
                .filter_map(|l| match l {
                    Layer::Glyph { ch, at, .. } => Some((*ch, *at)),
                    _ => None,
                })
                .collect();
            assert_eq!(words.iter().map(|(c, _)| *c).collect::<String>(), expected);
            let [x, y] = words[0].1;
            for &(_, [tx, ty]) in &words[1..] {
                assert!(tx >= x + 12 || ty >= y + 12);
                assert!(ty + 12 <= frame.size[1]);
            }
        }
    }
    #[test]
    fn cue_keeps_its_own_subject_after_same_tick_replacement() {
        let frame = sample(
            json!({}),
            "甲",
            vec![
                json!({"type":"despawn","start_ms":0,"entity":"a"}),
                json!({"type":"spawn","start_ms":0,"entity":{"id":"a","portrait":"a:other"}}),
            ],
        );
        assert_eq!(frame.actors[0].portrait.as_deref(), Some("a:other"));
        assert!(frame
            .layers
            .iter()
            .any(|l| matches!(l,Layer::Image{pic,..} if pic.path=="portrait.png")));
    }
}
