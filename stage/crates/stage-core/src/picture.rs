use super::*;

#[derive(Clone, Debug, PartialEq)]
pub struct Picture {
    pub path: String,
    pub crop: [i32; 4],
    pub anchor: Point,
    pub frame: usize,
}
impl Timeline {
    pub fn picture(&self, id: &str, state: Option<&str>, age: u64) -> Picture {
        let assets = &self.data["assets"];
        let item = &assets[id];
        let states = &item["states"];
        let name = state.or_else(|| actors::default_state(item));
        let pose = name.map_or(&Value::Null, |s| &states[s]);
        let tick = if let Some(fps) = pose["fps"].as_u64() {
            age * fps / 1000
        } else {
            age / pose["frame_ms"].as_u64().unwrap_or(100)
        };
        let slots = list(&pose["slots"]);
        let frames = list(&pose["frames"]);
        let frame = tick as usize % slots.len().max(frames.len()).max(1);
        let cell = if slots.is_empty() {
            item
        } else {
            &assets[format!(
                "{}:{}",
                id.split(':').next().unwrap(),
                string(&slots[frame])
            )]
        };
        let file = pose["paths"][frame]
            .as_str()
            .or(pose["path"].as_str())
            .unwrap_or_else(|| string(&cell["path"]));
        let [w, h] = point(&cell["logical_size"]);
        let anchor = match cell["anchor"].as_str() {
            Some("top_left") => [0, 0],
            _ if cell["anchor"].is_array() => point(&cell["anchor"]),
            _ if cell["kind"] == "background" => [0, 0],
            _ => [w / 2, h],
        };
        let crop = if cell["crop"].is_array() {
            std::array::from_fn(|i| int(&cell["crop"][i]))
        } else {
            [frames.get(frame).map_or(0, int) * w, 0, w, h]
        };
        Picture {
            path: self.path(id, file),
            anchor,
            frame,
            crop,
        }
    }
}
