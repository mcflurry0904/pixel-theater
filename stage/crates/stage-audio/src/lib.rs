//! A fixed-rate mixer. All clocks are sample indices. Decoding and synthesis
//! happen at load time, so pulling blocks requires no I/O or new allocation.
pub mod apu;
pub mod file;
mod voice;
use anyhow::{bail, Context, Result};
use serde_json::Value;
use stage_core::{list, ms, string, Timeline};
use std::{collections::BTreeMap, sync::Arc};

pub const RATE: u32 = 48_000;
pub type Stereo = [f32; 2];
const CHANNELS: [&str; 4] = ["lead", "harmony", "bass", "noise"];
fn samples(ms: u64) -> usize {
    ms as usize * 48
}

// The DC blocker precedes the faders. This keeps exact silent windows and
// makes seeking independent of the order in which blocks are requested.
fn block_dc<const N: usize>(frames: &mut [[f32; N]]) {
    let mut mean = [0.; N];
    for frame in frames {
        for (sample, dc) in frame.iter_mut().zip(&mut mean) {
            *dc += 0.003 * (*sample - *dc);
            *sample -= *dc;
        }
    }
}
enum Sound {
    Stereo(Vec<Stereo>),
    Stems(Vec<[f32; 4]>),
}
impl Sound {
    fn mono(data: Vec<f32>, gain: f32) -> Self {
        let mut pcm: Vec<_> = data.into_iter().map(|s| [s * gain; 2]).collect();
        block_dc(&mut pcm);
        Self::Stereo(pcm)
    }
    fn len(&self) -> usize {
        match self {
            Self::Stereo(v) => v.len(),
            Self::Stems(v) => v.len(),
        }
    }
}
struct Bank<'a, F> {
    timeline: &'a Timeline,
    read: F,
    sounds: BTreeMap<String, Arc<Sound>>,
}
impl<F: FnMut(&str) -> Result<Vec<u8>>> Bank<'_, F> {
    fn get(&mut self, id: &str) -> Result<Arc<Sound>> {
        if let Some(sound) = self.sounds.get(id) {
            return Ok(sound.clone());
        }
        let a = &self.timeline.data["assets"][id];
        let duration = ms(&a["duration_ms"]);
        let sound = Arc::new(match string(&a["source_type"]) {
            "synth_bgm" => {
                let track = string(&a["bgm"]["track_id"]);
                if track != "skip" {
                    bail!("missing built-in track {track}")
                }
                let mut data = apu::skip(duration);
                for (i, ch) in CHANNELS.iter().enumerate() {
                    if !list(&a["bgm"]["channels"]).iter().any(|v| v == ch) {
                        for s in &mut data {
                            s[i] = 0.;
                        }
                    }
                }
                block_dc(&mut data);
                Sound::Stems(data)
            }
            "synth_sfxr" => {
                let s = &a["sfxr"];
                Sound::mono(
                    apu::tone(
                        string(&s["waveform"]),
                        ms(&s["frequency_hz"]) as f64,
                        ms(&s["attack_ms"]),
                        ms(&s["decay_ms"]),
                        duration,
                    ),
                    0.31,
                )
            }
            _ => {
                let path = self.timeline.path(id, string(&a["path"]));
                let mut data =
                    file::decode((self.read)(&path)?).with_context(|| format!("decode {path}"))?;
                data.resize(samples(duration), [0.; 2]);
                block_dc(&mut data);
                Sound::Stereo(data)
            }
        });
        self.sounds.insert(id.into(), sound.clone());
        Ok(sound)
    }
}

#[derive(Clone, Copy)]
struct Fade {
    from: [f32; 5],
    to: [f32; 5], // four independent stems and a file gain
    start: usize,
    duration: usize,
}
impl Fade {
    const FULL: Self = Self {
        from: [1.; 5],
        to: [1.; 5],
        start: 0,
        duration: 0,
    };
    fn at(self, t: usize) -> [f32; 5] {
        let delta = t.saturating_sub(self.start);
        if delta >= self.duration {
            return self.to;
        }
        let f = delta as f32 / self.duration as f32;
        std::array::from_fn(|i| self.from[i] + (self.to[i] - self.from[i]) * f)
    }
    fn silence(self, start: usize) -> Self {
        Self {
            from: self.at(start),
            to: [0.; 5],
            start,
            duration: 96,
        }
    }
}
#[derive(Default)]
struct Mix {
    gain: f32,
    mute: [bool; 4],
}
impl Mix {
    fn set(&mut self, prev: Fade, e: &Value, start: usize) -> Fade {
        if let Some(g) = e["gain"].as_u64() {
            self.gain = g as f32 / 100.;
        }
        if let Some(ch) = e["mute_channels"].as_array() {
            self.mute = CHANNELS.map(|name| ch.iter().any(|v| v == name));
        }
        let to = std::array::from_fn(|i| if i < 4 && self.mute[i] { 0. } else { self.gain });
        Fade {
            from: prev.at(start),
            to,
            start,
            duration: samples(ms(&e["fade_ms"])),
        }
    }
}

struct Clip {
    sound: Arc<Sound>,
    start: usize,
    end: usize,
    // Absolute sample boundary, independent of splits and beat changes.
    media_end: usize,
    offset: usize,
    fade: Fade,
}
impl Clip {
    fn mix(&self, start: usize, out: &mut [Stereo]) {
        let first = self.start.max(start);
        let last = self.end.min(start + out.len());
        if first >= last {
            return;
        }
        let mut phase = (self.offset + first - self.start) % self.sound.len();
        for (t, dst) in (first..last).zip(&mut out[first - start..last - start]) {
            let gain = self.fade.at(t);
            let frame = match &*self.sound {
                Sound::Stereo(v) => v[phase].map(|s| s * gain[4]),
                Sound::Stems(v) => {
                    let [a, b, c, d] = std::array::from_fn(|i| v[phase][i] * gain[i]);
                    [a + b * 0.78 + c + d * 0.9, a * 0.82 + b + c + d]
                }
            };
            dst[0] += frame[0];
            dst[1] += frame[1];
            phase = (phase + 1) % self.sound.len();
        }
    }
}

pub struct Mixer {
    clips: Vec<Clip>,
    pub frames: usize,
}
impl Mixer {
    pub fn new(timeline: &Timeline, read: impl FnMut(&str) -> Result<Vec<u8>>) -> Result<Self> {
        let mut bank = Bank {
            timeline,
            read,
            sounds: BTreeMap::new(),
        };
        let mut mixer = Self {
            clips: vec![],
            frames: samples(timeline.total_duration_ms),
        };
        let mut last_voice = BTreeMap::new();
        for (index, beat) in timeline.beats.iter().enumerate() {
            if beat.index == 0 {
                last_voice.clear()
            }
            let b = timeline.beat(beat);
            let initial = &b["initial"];
            let begin = samples(beat.start_ms);
            let end = begin + samples(ms(&b["duration_ms"]));
            let exit = timeline
                .beats
                .get(index + 1)
                .map_or(mixer.frames, |next| samples(next.start_ms));
            let next_scene = timeline
                .beats
                .get(index + 1)
                .is_some_and(|next| next.scene != beat.scene);
            let boundary = end
                + if next_scene {
                    samples(ms(
                        &timeline.data["scenes"][beat.scene]["transition_out"]["duration_ms"]
                    ))
                } else {
                    0
                };
            let mut mix = Mix {
                gain: 1.,
                ..Mix::default()
            };
            let mut fade = mix.set(Fade::FULL, &initial["bgm_mix"], begin);
            let mut main = None;
            if let Some(id) = initial["bgm"].as_str() {
                main = Some(mixer.track(
                    &mut bank,
                    id,
                    begin,
                    exit,
                    ms(&initial["bgm_offset_ms"]),
                    fade,
                )?);
            }
            let mut loops = BTreeMap::new();
            let loop_end = |s: &Value| {
                if next_scene && s["persist_across_scenes"] != true {
                    boundary
                } else {
                    exit
                }
            };
            for (id, s) in initial["looping_sfx"].as_object().into_iter().flatten() {
                let i = mixer.add(
                    bank.get(id)?,
                    begin,
                    loop_end(s),
                    samples(ms(&s["offset_ms"])),
                    Fade::FULL,
                );
                loops.insert(id.as_str(), i);
            }
            let mut cast: BTreeMap<_, _> = initial["entities"]
                .as_object()
                .into_iter()
                .flatten()
                .map(|(id, a)| (id.as_str(), a))
                .collect();
            for e in list(&b["events"]) {
                let at = begin + samples(ms(&e["start_ms"]));
                let id = string(&e["asset"]);
                match string(&e["type"]) {
                    "bgm_play" => {
                        if let Some(i) = main {
                            mixer.clips[i].end = mixer.clips[i].end.min(at);
                        }
                        main = Some(mixer.track(&mut bank, id, at, exit, 0, fade)?);
                    }
                    "bgm_stop" => {
                        if let Some(i) = main.take() {
                            if e["hard_cut"] == true {
                                mixer.split(i, at, fade.silence(at), Some(at + 96));
                            } else {
                                mixer.clips[i].end = mixer.clips[i].end.min(at);
                            }
                        }
                    }
                    "bgm_mix" => {
                        fade = mix.set(fade, e, at);
                        if let Some(i) = main {
                            main = mixer.split(i, at, fade, None);
                        }
                    }
                    "sfx" => {
                        let sound = bank.get(id)?;
                        if e["loop"] == true {
                            let i = mixer.add(sound, at, loop_end(e), 0, Fade::FULL);
                            if let Some(old) = loops.insert(id, i) {
                                mixer.clips[old].end = at;
                            }
                        } else {
                            let until = at + sound.len();
                            mixer.add(sound, at, until, 0, Fade::FULL);
                        }
                    }
                    "spawn" => {
                        let a = &e["entity"];
                        let who = string(&a["id"]);
                        cast.insert(who, a);
                        last_voice.remove(who);
                    }
                    "say" => {
                        let who = string(&e["entity"]);
                        if let Some(v) = cast.get(who).and_then(|a| a.get("voice_blip")) {
                            mixer.voice(
                                &mut bank,
                                e,
                                v,
                                begin,
                                last_voice.entry(who).or_default(),
                            )?;
                        }
                    }
                    _ => (),
                }
            }
            // A scene starts with the default mix, even during transition_in.
            if next_scene && boundary < exit {
                if let Some(i) = main {
                    mixer.split(i, boundary, Fade::FULL, None);
                }
            }
        }
        Ok(mixer)
    }
    fn track<F: FnMut(&str) -> Result<Vec<u8>>>(
        &mut self,
        bank: &mut Bank<F>,
        id: &str,
        start: usize,
        end: usize,
        ms: u64,
        fade: Fade,
    ) -> Result<usize> {
        let sound = bank.get(id)?;
        let offset = samples(ms);
        let i = self.add(sound, start, end, offset, fade);
        if bank.timeline.data["assets"][id]["loop"] != true {
            let clip = &mut self.clips[i];
            clip.media_end = start + clip.sound.len().saturating_sub(offset);
            clip.end = end.min(clip.media_end);
        }
        Ok(i)
    }
    fn add(
        &mut self,
        sound: Arc<Sound>,
        start: usize,
        end: usize,
        offset: usize,
        fade: Fade,
    ) -> usize {
        let i = self.clips.len();
        self.clips.push(Clip {
            sound,
            start,
            end,
            media_end: usize::MAX,
            offset,
            fade,
        });
        i
    }
    fn split(&mut self, i: usize, at: usize, mut fade: Fade, tail: Option<usize>) -> Option<usize> {
        let clip = &mut self.clips[i];
        if at > clip.end {
            return None;
        }
        let end = tail.unwrap_or(clip.end).min(clip.media_end);
        if tail.is_some() {
            fade.duration = end - at;
        }
        let next = Clip {
            start: at,
            end,
            fade,
            media_end: clip.media_end,
            offset: clip.offset + at - clip.start,
            sound: clip.sound.clone(),
        };
        clip.end = at;
        self.clips.push(next);
        Some(self.clips.len() - 1)
    }
    pub fn render(&self, start: usize, out: &mut [Stereo]) {
        out.fill([0.; 2]);
        let n = out.len().min(self.frames.saturating_sub(start));
        for c in &self.clips {
            c.mix(start, &mut out[..n]);
        }
        for frame in &mut out[..n] {
            for s in frame {
                *s /= 1. + s.abs();
            }
        }
    }
    pub fn pcm(&self) -> Vec<Stereo> {
        let mut out = vec![[0.; 2]; self.frames];
        self.render(0, &mut out);
        out
    }
}

#[cfg(test)]
mod tests;
