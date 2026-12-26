//! Sample already scheduled commands against one beat's entry snapshot.
use crate::{int, list, ms, point, string};
use serde_json::Value;
use std::collections::BTreeMap;

#[derive(Clone, Debug, PartialEq)]
pub struct Actor {
    pub id: String,
    pub asset: String,
    pub state: Option<String>,
    pub left: bool,
    pub filter: String,
    pub position: [i32; 2],
    pub jitter: [i32; 2],
    pub emote: Option<String>,
    pub age_ms: u64,
    pub portrait: Option<String>,
}

/// Round the *absolute* coordinate to nearest, ties to even (including negatives).
pub fn lerp(a: i32, b: i32, t: u64, duration: u64) -> i32 {
    if t >= duration {
        return b;
    }
    let n = i128::from(a) * i128::from(duration - t) + i128::from(b) * i128::from(t);
    let d = i128::from(duration);
    let q = n.div_euclid(d);
    let r = 2 * n.rem_euclid(d);
    (q + i128::from(r > d || (r == d && q % 2 != 0))) as i32
}

// Commands run on wall time even when the animation clock is stopped.
// Ordered starts let overlapping freeze windows share one resume point.
fn visit<'a>(beat: &'a Value, t: u64, mut apply: impl FnMut(&'a Value, u64)) -> u64 {
    let mut running = 0;
    let mut resume = if beat["initial"]["world"]["paused"] == true {
        u64::MAX
    } else {
        0
    };
    for event in list(&beat["events"]) {
        let start = ms(&event["start_ms"]);
        if start > t {
            break;
        }
        let now = running + start.saturating_sub(resume);
        apply(event, now);
        let end = match event["type"].as_str() {
            Some("hitstop") => ms(&event["end_ms"]),
            Some("cut_in") => {
                ms(&event["end_ms"]).min(start.saturating_add(ms(&event["hitstop_ms"])))
            }
            _ => continue,
        };
        running = now;
        resume = resume.max(end);
    }
    running + t.saturating_sub(resume)
}

pub fn elapsed(beat: &Value, t: u64) -> u64 {
    visit(beat, t, |_, _| {})
}

fn jitter(id: &str, ms: u64, amplitude: i32) -> [i32; 2] {
    let mut seed = id.bytes().fold((ms / 32) as u32, |n, c| {
        n.wrapping_mul(16777619) ^ u32::from(c)
    });
    let mut offset = std::array::from_fn(|_| {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        ((seed >> 16) as i32 % (amplitude * 2 + 1)) - amplitude
    });
    if offset == [0, 0] {
        offset[0] = amplitude;
    }
    offset
}

pub(crate) fn default_state(meta: &Value) -> Option<&str> {
    meta["default_state"].as_str().or_else(|| {
        if meta["path"].is_string() {
            return None;
        }
        let states = meta["states"].as_object()?;
        if states.contains_key("idle") {
            Some("idle")
        } else {
            states.keys().min().map(String::as_str)
        }
    })
}

struct Node<'a> {
    actor: Actor,
    host: Option<&'a str>,
    offset: [i32; 2],
    motion: Option<&'a Value>,
    since: u64,
}

impl<'a> Node<'a> {
    fn new(raw: &'a Value, assets: &Value, since: u64) -> Self {
        let asset = string(&raw["asset"]);
        let state = raw["state"]
            .as_str()
            .or_else(|| default_state(&assets[asset]));
        Self {
            actor: Actor {
                id: string(&raw["id"]).into(),
                asset: asset.into(),
                state: state.map(str::to_owned),
                left: raw["facing"] == "left",
                filter: raw["filter"].as_str().unwrap_or("none").into(),
                position: point(&raw["position"]),
                jitter: [0; 2],
                emote: None,
                age_ms: 0,
                portrait: raw["portrait"].as_str().map(str::to_owned),
            },
            host: raw["attached_to"].as_str(),
            offset: point(&raw["offset"]),
            motion: None,
            since,
        }
    }

    // Every link shares the root's facing. Accumulate the right-facing offsets
    // before reflecting, so a deep chain needs neither recursion nor pixel ticks.
    fn sample(&self, nodes: &BTreeMap<&str, Node>, t: u64) -> Actor {
        let mut actor = self.actor.clone();
        let mut root = self;
        let [mut dx, mut dy] = [0, 0];
        for _ in 0..nodes.len() {
            let Some(host) = root.host else { break };
            dx += root.offset[0];
            dy += root.offset[1];
            root = &nodes[host];
            for (delta, inherited) in actor.jitter.iter_mut().zip(root.actor.jitter) {
                *delta += inherited;
            }
        }
        actor.left = root.actor.left;
        let [x, y] = if let Some(m) = root.motion {
            let from = point(&m["from"]);
            let to = point(&m["to"]);
            let elapsed = t - ms(&m["start_ms"]);
            let duration = ms(&m["duration_ms"]);
            [0, 1].map(|i| lerp(from[i], to[i], elapsed, duration))
        } else {
            root.actor.position
        };
        actor.position = [if actor.left { x - dx } else { x + dx }, y + dy];
        actor
    }
}

fn detach(nodes: &mut BTreeMap<&str, Node>, id: &str, at: u64) {
    if nodes[id].host.is_some() {
        let pose = nodes[id].sample(nodes, at);
        let child = nodes.get_mut(id).unwrap();
        child.host = None;
        child.actor.left = pose.left;
        child.actor.position = pose.position;
    }
}

/// `ages` holds each surviving pose's animation time at beat entry.
pub fn actors(beat: &Value, assets: &Value, t: u64, ages: &BTreeMap<String, u64>) -> Vec<Actor> {
    let mut nodes = BTreeMap::new();
    for (id, raw) in beat["initial"]["entities"]
        .as_object()
        .into_iter()
        .flatten()
    {
        let mut node = Node::new(raw, assets, 0);
        node.actor.age_ms = ages.get(id).copied().unwrap_or(0);
        nodes.insert(id.as_str(), node);
    }
    let clock = visit(beat, t, |event, now| {
        let at = ms(&event["start_ms"]);
        let raw = &event["entity"];
        let kind = string(&event["type"]);
        if kind == "spawn" {
            nodes.insert(string(&raw["id"]), Node::new(raw, assets, now));
            return;
        }
        let Some(id) = raw.as_str() else {
            return;
        };
        match kind {
            "despawn" => {
                let children: Vec<_> = nodes
                    .iter()
                    .filter_map(|(&key, n)| (n.host == Some(id)).then_some(key))
                    .collect();
                for child in children {
                    detach(&mut nodes, child, at);
                }
                nodes.remove(id);
            }
            "detach" => detach(&mut nodes, id, at),
            _ => {
                let Some(node) = nodes.get_mut(id) else {
                    return;
                };
                match kind {
                    "attach" => {
                        node.host = event["host"].as_str();
                        node.offset = point(&event["offset"]);
                        node.motion = None;
                    }
                    "face" | "move" => {
                        node.actor.left = event["resolved_facing"] == "left";
                        if kind == "move" {
                            node.motion = Some(event);
                        }
                    }
                    "set_filter" => node.actor.filter = string(&event["filter"]).into(),
                    "set_state" => {
                        node.actor.state = event["state"].as_str().map(str::to_owned);
                        node.actor.age_ms = 0;
                        node.since = now;
                    }
                    "jitter" if t < ms(&event["end_ms"]) => {
                        node.actor.jitter = jitter(id, t - at, int(&event["amplitude"]));
                    }
                    "emote" if t < ms(&event["end_ms"]) => {
                        node.actor.emote = event["symbol"].as_str().map(str::to_owned);
                    }
                    _ => {}
                }
            }
        }
    });
    let mut result: Vec<_> = nodes
        .values()
        .map(|n| {
            let mut actor = n.sample(&nodes, t);
            actor.age_ms += clock - n.since;
            actor
        })
        .collect();
    result.sort_by_key(|actor| actor.position[1]);
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn snap_absolute_ties_and_wide_products() {
        assert_eq!(lerp(40, 61, 50, 100), 50);
        assert_eq!(lerp(40, 63, 50, 100), 52);
        assert_eq!(lerp(1, 2, 1, 2), 2);
        assert_eq!(lerp(-1, 0, 1, 2), 0);
        assert_eq!(lerp(0, -3, 1, 2), -2);
        assert_eq!(lerp(3, -4, 0, 0), -4);
        assert_eq!(lerp(i32::MAX, 1, u64::MAX / 2, u64::MAX), 1 << 30);
    }

    #[test]
    fn nested_mirrors_detach_mid_motion_and_survive_departure() {
        let beat = json!({
            "initial":{"entities":{
                "a":{"id":"a","asset":"p:x","position":[40,90]},
                "b":{"id":"b","asset":"p:x","position":[45,89],"attached_to":"a","offset":[5,-1]},
                "c":{"id":"c","asset":"p:x","position":[10,15]}
            }},
            "events":[
                {"type":"move","entity":"a","start_ms":0,"duration_ms":100,"from":[40,90],"to":[63,90],"resolved_facing":"right"},
                {"type":"attach","entity":"c","host":"b","offset":[3,-5],"start_ms":1},
                {"type":"face","entity":"a","resolved_facing":"left","start_ms":10},
                {"type":"detach","entity":"b","start_ms":50},
                {"type":"despawn","entity":"b","start_ms":60}
            ]
        });
        let sample = |t| actors(&beat, &Value::Null, t, &BTreeMap::new());
        assert_eq!(sample(1)[0].position, [48, 84]);
        let turn = sample(10);
        assert!(turn.iter().all(|a| a.left));
        assert_eq!(turn[0].position, [34, 84]);
        assert_eq!(sample(59)[1].position, [47, 89]);
        let end = sample(100);
        assert_eq!(end.len(), 2);
        assert_eq!(end[0].position, [44, 84]);
        assert_eq!(end[1].position, [63, 90]);
    }

    #[test]
    fn merged_freezes_pause_only_animation() {
        let mut beat = json!({
            "initial":{"entities":{"a":{"id":"a","asset":"p:x","position":[0,10]}}},
            "events":[
                {"type":"hitstop","start_ms":10,"end_ms":60},
                {"type":"cut_in","entity":"a","start_ms":30,"end_ms":120,"hitstop_ms":50},
                {"type":"set_state","entity":"a","start_ms":40,"state":"idle"},
                {"type":"move","entity":"a","start_ms":50,"duration_ms":50,"from":[0,10],"to":[50,10],"resolved_facing":"left"}
            ]
        });
        let ages = BTreeMap::from([("a".to_string(), 30)]);
        assert_eq!(elapsed(&beat, 100), 30);
        assert_eq!(actors(&beat, &Value::Null, 35, &ages)[0].age_ms, 40);
        assert_eq!(actors(&beat, &Value::Null, 100, &ages)[0].age_ms, 20);
        beat["initial"]["world"]["paused"] = true.into();
        let actor = actors(&beat, &Value::Null, 75, &ages).remove(0);
        assert_eq!(actor.age_ms, 0);
        assert_eq!(actor.position, [25, 10]);
        assert!(actor.left);
    }

    #[test]
    fn respawn_clears_transient_state_and_restores_default_pose() {
        let assets = json!({"p:x":{"states":{"a":{},"idle":{}}}});
        let beat = json!({
            "initial":{"entities":{"a":{"id":"a","asset":"p:x","position":[10,10]}}},
            "events":[
                {"type":"jitter","entity":"a","start_ms":0,"end_ms":120,"amplitude":2},
                {"type":"emote","entity":"a","start_ms":0,"end_ms":90,"symbol":"!"},
                {"type":"set_filter","entity":"a","start_ms":30,"filter":"grayscale"},
                {"type":"despawn","entity":"a","start_ms":60},
                {"type":"spawn","entity":{"id":"a","asset":"p:x","position":[40,50],"portrait":"p:y"},"start_ms":61}
            ]
        });
        let sample = |t| actors(&beat, &assets, t, &BTreeMap::new());
        assert_eq!(sample(45), sample(45));
        assert_ne!(sample(0)[0].jitter, sample(45)[0].jitter);
        assert_eq!(sample(45)[0].emote.as_deref(), Some("!"));
        assert_eq!(sample(45)[0].filter, "grayscale");
        assert!(sample(60).is_empty());
        let fresh = sample(62).remove(0);
        assert_eq!(fresh.age_ms, 1);
        assert_eq!(fresh.state.as_deref(), Some("idle"));
        assert_eq!(fresh.portrait.as_deref(), Some("p:y"));
        assert_eq!(fresh.filter, "none");
        assert_eq!(fresh.emote, None);
        assert_eq!(fresh.jitter, [0, 0]);
    }
}
