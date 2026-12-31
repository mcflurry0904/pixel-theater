//! Random-access playback of compiled snapshots. Scheduling and validation belong upstream.
pub mod actors;
mod layout;
mod picture;
pub mod text;
use actors::{actors, elapsed, lerp, Actor};
use anyhow::{Context, Result};
pub use layout::*;
pub use picture::Picture;
use serde_json::Value;
use std::collections::BTreeMap;

pub type Point = [i32; 2];
pub type Color = [u8; 4];
pub fn ms(v: &Value) -> u64 {
    v.as_u64().unwrap_or_default()
}
pub fn int(v: &Value) -> i32 {
    v.as_i64().unwrap_or_default() as i32
}
pub fn point(v: &Value) -> Point {
    [int(&v[0]), int(&v[1])]
}
pub fn string(v: &Value) -> &str {
    v.as_str().unwrap_or_default()
}
pub fn list(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}

#[derive(Debug)]
pub struct Beat {
    pub start_ms: u64,
    pub scene: usize,
    pub index: usize,
    ages: BTreeMap<String, u64>,
    background_age: u64,
    previous_target: Point,
}
#[derive(Debug)]
pub struct Timeline {
    pub data: Value,
    pub beats: Vec<Beat>,
    pub total_duration_ms: u64,
    pub canvas: Point,
    pub size: Point,
    pub dock: bool,
    pub box_height: i32,
    mounts: BTreeMap<String, String>,
}
#[derive(Debug, Clone, PartialEq)]
pub struct Camera {
    pub origin: Point,
    pub zoom: i32,
}
#[derive(Debug, Clone, PartialEq)]
pub struct FramePlan {
    pub size: Point,
    pub canvas: Point,
    pub time_ms: u64,
    pub beat: usize,
    pub local_ms: u64,
    pub actors: Vec<Actor>,
    pub camera: Camera,
    pub layers: Vec<Layer>,
}
fn focus(canvas: Point, cam: &Value, cast: &[Actor]) -> Point {
    let target = &cam["target"];
    if target.is_array() {
        return point(target);
    }
    cast.iter()
        .find(|a| a.id == string(target))
        .map_or(canvas.map(|n| n / 2), |a| a.position)
}
fn camera(canvas: Point, previous: Point, beat: &Value, cast: &[Actor], t: u64) -> Camera {
    let cam = &beat["initial"]["camera"];
    let zoom = int(&cam["zoom"]).max(1);
    let target = focus(canvas, cam, cast);
    let pan = ms(&cam["pan_ms"]);
    let mut origin = [0; 2];
    let shake = list(&beat["events"])
        .iter()
        .find(|e| e["type"] == "camera_shake" && active(e, t));
    for axis in 0..2 {
        let n = canvas[axis];
        let center = if t >= pan {
            target[axis]
        } else {
            lerp(previous[axis], target[axis], t, pan)
        };
        let mut start = center - (n / zoom) / 2;
        if let Some(e) = shake {
            let a = int(&e["amplitude"]) as i64;
            let tick = (t - ms(&e["start_ms"])) / 24;
            let r = (tick + axis as u64 * 7919).wrapping_mul(0x9e3779b97f4a7c15) >> 32;
            start = start.saturating_add((r as i64 % (2 * a + 1) - a) as i32);
        }
        if cam["clamp_to_bounds"] != false || shake.is_some() {
            start = start.clamp(0, n - (n + zoom - 1) / zoom);
        }
        origin[axis] = start;
    }
    Camera { origin, zoom }
}
fn active(e: &Value, t: u64) -> bool {
    ms(&e["start_ms"]) <= t && t < ms(&e["end_ms"])
}

impl Timeline {
    pub fn load(json: &str) -> Result<Self> {
        let data: Value = serde_json::from_str(json)?;
        let mounts = list(&data["asset_packs"])
            .iter()
            .map(|m| {
                let dir = string(&m["manifest"]).replace('\\', "/");
                (
                    string(&m["pack_id"]).to_owned(),
                    dir.rsplit_once('/')
                        .map_or(String::new(), |(d, _)| format!("{d}/")),
                )
            })
            .collect();
        let canvas = point(&data["stage"]["logical_canvas"]);
        let dialogue = &data["stage"]["dialogue_box"];
        let dock = dialogue["layout"] != "bottom_overlay_safe";
        let box_height = if dock {
            44
        } else {
            int(&dialogue["safe_height"])
        };
        let size = [canvas[0], canvas[1] + if dock { box_height } else { 0 }];
        let mut beats = vec![];
        let mut now = 0;
        for (scene, s) in list(&data["scenes"]).iter().enumerate() {
            now += ms(&s["transition_in"]["duration_ms"]);
            let mut ages = BTreeMap::new();
            let mut previous_target = canvas.map(|n| n / 2);
            let mut background_age = 0;
            for (index, b) in list(&s["beats"]).iter().enumerate() {
                let duration = b["duration_ms"]
                    .as_u64()
                    .context("expected compiled beat duration_ms")?;
                let cast = actors(b, &data["assets"], duration, &ages);
                beats.push(Beat {
                    start_ms: now,
                    scene,
                    index,
                    ages,
                    previous_target,
                    background_age,
                });
                previous_target = focus(canvas, &b["initial"]["camera"], &cast);
                ages = cast.into_iter().map(|a| (a.id, a.age_ms)).collect();
                background_age += elapsed(b, duration);
                now += duration;
            }
            now += ms(&s["transition_out"]["duration_ms"]);
        }
        beats
            .first()
            .context("expected a compiled timeline with beats")?;
        Ok(Self {
            data,
            beats,
            total_duration_ms: now,
            canvas,
            size,
            dock,
            box_height,
            mounts,
        })
    }
    pub fn beat(&self, b: &Beat) -> &Value {
        &self.data["scenes"][b.scene]["beats"][b.index]
    }
    pub fn path(&self, id: &str, file: &str) -> String {
        let pack = id.split(':').next().unwrap();
        format!(
            "{}{}",
            self.mounts.get(pack).map_or("", String::as_str),
            file.replace('\\', "/")
        )
    }
    pub fn frame(&self, index: u64, fps: u32) -> FramePlan {
        self.at((index as u128 * 1000 / fps as u128) as u64)
    }
    pub fn at(&self, time_ms: u64) -> FramePlan {
        // Include the incoming transition in the search key of the first beat.
        let i = self
            .beats
            .partition_point(|b| {
                let before = if b.index == 0 {
                    ms(&self.data["scenes"][b.scene]["transition_in"]["duration_ms"])
                } else {
                    0
                };
                b.start_ms - before <= time_ms
            })
            .saturating_sub(1);
        let clock = &self.beats[i];
        let scene = &self.data["scenes"][clock.scene];
        let b = self.beat(clock);
        let duration = ms(&b["duration_ms"]);
        let t = time_ms.saturating_sub(clock.start_ms).min(duration);
        let incoming = time_ms < clock.start_ms;
        let outgoing = !incoming && t == duration;
        let mut snapshot;
        let view = if incoming {
            snapshot = b.clone();
            snapshot["events"] = Value::Null;
            &snapshot
        } else {
            b
        };
        let cast = actors(view, &self.data["assets"], t, &clock.ages);
        let camera = camera(self.canvas, clock.previous_target, view, &cast, t);
        let mut plan = FramePlan {
            size: self.size,
            canvas: self.canvas,
            time_ms,
            beat: i,
            local_ms: t,
            actors: cast,
            camera,
            layers: vec![],
        };
        let age = clock.background_age + elapsed(view, t);
        self.world(
            &mut plan,
            string(&scene["background"]),
            age,
            &view["initial"]["world"],
        );
        if !incoming && !outgoing {
            self.foreground(&mut plan, b);
        }
        if incoming || outgoing {
            let trans = &scene[if incoming {
                "transition_in"
            } else {
                "transition_out"
            }];
            let len = ms(&trans["duration_ms"]);
            let covered = if incoming {
                clock.start_ms - time_ms
            } else {
                time_ms - clock.start_ms - duration
            };
            if let Some(progress) = (covered.min(len) * 256).checked_div(len) {
                plan.transition(trans, progress as i32);
            }
        }
        plan
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    fn sample() -> Value {
        let beat = json!({"duration_ms":200,"initial":{"camera":{"zoom":2,"target":[240,135],"pan_ms":50}},
            "events":[{"type":"camera_shake","amplitude":5,"start_ms":60,"end_ms":200}]});
        let scene = json!({"background":"a:bg","transition_in":{"type":"iris_wipe","duration_ms":50},
            "beats":[beat,beat],"transition_out":{"type":"pixel_curtain","duration_ms":100}});
        json!({"version":"0.1","stage":{"logical_canvas":[240,135]},"scenes":[scene,scene],
            "asset_packs":[{"pack_id":"a","manifest":"media/art/manifest.json"}],
            "assets":{"a:bg":{"kind":"background","path":"bg.png","logical_size":[240,135]},
            "a:p":{"logical_size":[10,16],"path":"p.png","states":{"idle":{"frames":[2,0,1],"frame_ms":50},
            "go":{"paths":["one.png","two.png"],"slots":["p","q"],"fps":12}}},
            "a:q":{"logical_size":[5,6],"crop":[17,3,5,6],"anchor":[1,5]}}})
    }
    #[test]
    fn sample_at_boundaries() {
        let timeline = Timeline::load(&sample().to_string()).unwrap();
        assert_eq!(timeline.total_duration_ms, 1100);
        assert_eq!(timeline.size, [240, 179]);
        assert_eq!(timeline.at(50).camera.origin, [60, 34]);
        assert_eq!(timeline.at(100).camera.origin, [120, 67]);
        for t in 110..250 {
            let [x, y] = timeline.at(t).camera.origin;
            assert!((0..=120).contains(&x) && (0..=67).contains(&y));
        }
        assert_eq!(timeline.at(250).beat, 1);
        assert!(matches!(
            timeline.at(500).layers.last(),
            Some(Layer::Transition { coverage: 128, .. })
        ));
        assert!(matches!(
            timeline.at(550).layers.last(),
            Some(Layer::Transition { coverage: 256, .. })
        ));
        assert_eq!(timeline.frame(36, 60), timeline.at(600));
        assert_eq!(timeline.at(600).beat, 2);
    }
    #[test]
    fn per_slot_geometry_and_horizontal_strip() {
        let mut source = sample();
        source["stage"]["dialogue_box"] = json!({"layout":"bottom_overlay_safe","safe_height":32});
        let timeline = Timeline::load(&source.to_string()).unwrap();
        assert_eq!(timeline.size, [240, 135]);
        assert_eq!(
            timeline.picture("a:p", Some("go"), 84),
            Picture {
                path: "media/art/two.png".into(),
                crop: [17, 3, 5, 6],
                anchor: [1, 5],
                frame: 1
            }
        );
        assert_eq!(
            timeline.picture("a:p", Some("idle"), 151).crop,
            [20, 0, 10, 16]
        );
    }
}
