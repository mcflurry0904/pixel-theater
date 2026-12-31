use super::*;
use stage_core::text::{letters, Letter};
fn voiced(c: char) -> bool {
    !(c.is_whitespace()
        || c.is_ascii_punctuation()
        || "，、。！？…—：；“”‘’【】（）《》·「」『』".contains(c))
}

fn synth(v: &Value, l: &Letter, shout: bool, rise: bool, index: usize) -> Sound {
    let mut hz = v["base_hz"]
        .as_f64()
        .unwrap_or_else(|| 440. * libm::exp2((ms(&v["base_midi"]) as f64 - 69.) / 12.));
    let mut wave = string(&v["waveform"]);
    let mut gain = 0.21;
    let mut attack = ms(&v["attack_ms"]);
    let decay = ms(&v["decay_ms"]);
    let jitter = ms(&v["jitter_cents"]) as i64;
    let seed = (l.ch as u32)
        .wrapping_add(index as u32)
        .wrapping_mul(2654435761);
    let cents = seed as i64 % (jitter * 2 + 1) - jitter;
    hz *= libm::exp2(cents as f64 / 1200.);
    if v["emotion_mod"] == true {
        if shout || l.color == "red" {
            wave = "pulse12";
            hz *= 1.5;
            gain = 0.29;
            attack /= 2;
        } else if l.color == "muted" {
            wave = "triangle";
            hz *= 0.5;
            gain = 0.115;
        }
        if rise {
            hz *= 1.25;
        }
    }
    Sound::mono(apu::tone(wave, hz, attack, decay, attack + decay), gain)
}

impl Mixer {
    pub(super) fn voice<F: FnMut(&str) -> Result<Vec<u8>>>(
        &mut self,
        bank: &mut Bank<F>,
        event: &Value,
        v: &Value,
        begin: usize,
        last: &mut Option<usize>,
    ) -> Result<()> {
        let glyphs = letters(event);
        let question = glyphs
            .iter()
            .rev()
            .find(|l| !l.ch.is_whitespace())
            .is_some_and(|l| matches!(l.ch, '?' | '？'));
        let mut left = glyphs.iter().filter(|l| voiced(l.ch)).count();
        let stop = begin + samples(ms(&event["end_ms"]));
        for (i, l) in glyphs.iter().enumerate().filter(|(_, l)| voiced(l.ch)) {
            let rise = question && left <= 2;
            left -= 1;
            let start = begin + samples(l.start_ms);
            if start >= stop {
                break;
            }
            if last.is_some_and(|prev| start - prev < samples(ms(&v["interval_ms"]))) {
                continue;
            }
            let sound = if let Some(id) = v["asset"].as_str() {
                bank.get(id)?
            } else {
                Arc::new(synth(v, l, event["box_style"] == "shout", rise, i))
            };
            let end = stop.min(begin + samples(l.end_ms)).min(start + sound.len());
            if start < end {
                let fade = if end < start + sound.len() {
                    let tail = (end - start).min(72);
                    Fade {
                        from: [1.; 5],
                        to: [0.; 5],
                        start: end - tail,
                        duration: tail.saturating_sub(1),
                    }
                } else {
                    Fade::FULL
                };
                self.add(sound, start, end, 0, fade);
                *last = Some(start);
            }
        }
        Ok(())
    }
}
