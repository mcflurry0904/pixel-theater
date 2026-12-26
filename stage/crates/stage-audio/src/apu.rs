//! Mono chip voices. Each trigger owns its phase, envelope, and noise state.
const SAMPLES_MS: usize = super::RATE as usize / 1000;
const PHASE_HZ: f64 = 4_294_967_296.0 / super::RATE as f64;

#[derive(Clone, Copy)]
enum Wave {
    Pulse(u32),
    Triangle,
    Noise(u8),
}

const PULSE12: Wave = Wave::Pulse(1 << 29);
const PULSE25: Wave = Wave::Pulse(1 << 30);
const PULSE50: Wave = Wave::Pulse(1 << 31);
const LONG: Wave = Wave::Noise(1);
const SHORT: Wave = Wave::Noise(6);

struct Oscillator {
    phase: u32,
    register: u16,
}

impl Oscillator {
    fn new() -> Self {
        Self {
            phase: 0,
            register: 0x5a35,
        }
    }

    // A 15-bit shift register. The feedback tap selects 32767 or 93 clocks.
    fn shift(&mut self, tap: u8) {
        let bit = (self.register ^ (self.register >> tap)) & 1;
        self.register = (self.register >> 1) | (bit << 14);
    }

    fn next(&mut self, wave: Wave, step: u32) -> f32 {
        let phase = self.phase;
        let wrapped;
        (self.phase, wrapped) = self.phase.overflowing_add(step);
        match wave {
            Wave::Pulse(high) => {
                if phase < high {
                    1.0
                } else {
                    // Balance the area under asymmetric pulses before mixing.
                    -(high as f32) / high.wrapping_neg() as f32
                }
            }
            Wave::Triangle => {
                let i = (phase >> 27).wrapping_add(8) & 31;
                let level = i.min(31 - i);
                (2.0 * level as f32 - 15.0) / 15.0
            }
            Wave::Noise(tap) => {
                let sign = self.register & 1;
                if wrapped {
                    self.shift(tap);
                }
                2.0 * sign as f32 - 1.0
            }
        }
    }
}

struct Voice {
    wave: Wave,
    hz: f64,
    // Fractional pitch offset at the attack, reaching nominal pitch in 24 ms.
    bend: f64,
    attack: usize,
    decay: usize,
}

impl Voice {
    fn samples(self, len: usize) -> impl Iterator<Item = f32> {
        let mut osc = Oscillator::new();
        let glide = (24 * SAMPLES_MS).min(len);
        let step = self.hz * PHASE_HZ;
        (0..len).map(move |i| {
            let left = len - 1 - i;
            let gain = if left == 0 {
                0.0
            } else if i < self.attack {
                i as f32 / self.attack as f32
            } else if left < self.decay {
                left as f32 / self.decay as f32
            } else {
                1.0
            };
            let offset = if i < glide {
                self.bend * (glide - i) as f64 / glide as f64
            } else {
                0.0
            };
            let increment = (step * (1.0 + offset) + 0.5) as u32;
            osc.next(self.wave, increment) * gain
        })
    }
}

/// Recipe-driven attack, sustain, decay. No pitch or duration randomization.
pub fn tone(wave: &str, hz: f64, attack_ms: u64, decay_ms: u64, duration_ms: u64) -> Vec<f32> {
    let wave = match wave {
        "pulse12" => PULSE12,
        "pulse25" => PULSE25,
        "pulse50" => PULSE50,
        "triangle" => Wave::Triangle,
        "noise" => LONG,
        _ => unreachable!("compiled waveform"),
    };
    Voice {
        wave,
        hz,
        bend: 0.0,
        attack: attack_ms as usize * SAMPLES_MS,
        decay: decay_ms as usize * SAMPLES_MS,
    }
    .samples(duration_ms as usize * SAMPLES_MS)
    .collect()
}

// Four bars. The melody uses (sixteenth, MIDI pitch, length) events.
const MELODY: &[(usize, i32, usize)] = &[
    (0, 74, 3),
    (3, 78, 1),
    (4, 81, 2),
    (7, 76, 1),
    (8, 74, 2),
    (10, 71, 2),
    (14, 69, 1),
    (16, 73, 3),
    (19, 76, 1),
    (20, 81, 2),
    (22, 79, 1),
    (24, 78, 2),
    (27, 76, 1),
    (28, 73, 3),
    (32, 71, 3),
    (35, 74, 1),
    (36, 79, 2),
    (39, 76, 1),
    (40, 74, 2),
    (42, 71, 2),
    (45, 67, 1),
    (46, 69, 1),
    (48, 66, 3),
    (51, 69, 1),
    (52, 74, 2),
    (54, 78, 1),
    (56, 76, 3),
    (59, 79, 1),
    (60, 73, 2),
    (63, 69, 1),
];
const ARPEGGIOS: [[i32; 8]; 4] = [
    [54, 62, 57, 66, 54, 62, 57, 64],
    [52, 61, 55, 64, 52, 61, 57, 67],
    [55, 62, 59, 64, 55, 62, 59, 66],
    [54, 62, 57, 66, 52, 61, 55, 64],
];
const ROOTS: [[i32; 4]; 4] = [
    [38, 45, 38, 40],
    [33, 40, 45, 42],
    [43, 38, 43, 45],
    [38, 45, 33, 37],
];

fn pitch(midi: i32, cents: i32) -> f64 {
    440.0 * libm::exp2(f64::from((midi - 69) * 100 + cents) / 1200.0)
}

/// Isolated lead, harmony, bass and percussion. Map every grid point from the
/// same loop length so rounding never accumulates between notes or repeats.
pub fn skip(duration_ms: u64) -> Vec<[f32; 4]> {
    let n = duration_ms as usize * SAMPLES_MS;
    let mut frames = vec![[0.0; 4]; n];
    // Light swing on odd sixteenths.
    let tick = |i: usize| ((i * 125 + i % 2 * 10) as u64 * n as u64 / 8000) as usize;
    let mut play =
        |lane: usize, start: usize, count: usize, wave: Wave, hz: f64, bend: f64, level: f32| {
            let from = tick(start);
            let span = tick(start + count) - from;
            let (gate, release) = [(93, 56), (84, 85), (97, 23), (76, 100)][lane];
            let len = span * gate / 100;
            let attack = (if lane == 3 { 12 } else { 2 * SAMPLES_MS }).min(len / 8);
            let decay = ((len - attack) * release / 100).max(1);
            let voice = Voice {
                wave,
                hz,
                bend,
                attack,
                decay,
            };
            for (frame, value) in frames[from..from + len].iter_mut().zip(voice.samples(len)) {
                frame[lane] = level * value;
            }
        };
    for &(start, note, count) in MELODY {
        let wave = if count == 1 { PULSE50 } else { PULSE25 };
        play(0, start, count, wave, pitch(note, 2), 0.034, 0.18);
    }
    for bar in 0..4 {
        for (i, note) in ARPEGGIOS[bar].into_iter().enumerate() {
            let wave = if i % 2 == 0 { PULSE25 } else { PULSE12 };
            play(
                1,
                bar * 16 + 2 * i + 1,
                1,
                wave,
                pitch(note, -4),
                -0.015,
                0.09,
            );
        }
        for (i, note) in ROOTS[bar].into_iter().enumerate() {
            play(
                2,
                bar * 16 + 4 * i,
                4,
                Wave::Triangle,
                pitch(note, 0),
                0.05,
                0.15,
            );
        }
        for i in 0..16 {
            let cell = bar * 16 + i;
            match i % 8 {
                0 => play(3, cell, 2, LONG, 420.0, 4.0, 0.12),
                4 => play(3, cell, 2, LONG, 9_800.0, 0.6, 0.087),
                2 | 6 => play(3, cell, 1, SHORT, 15_600.0, -0.1, 0.045),
                7 if bar % 2 == 1 => play(3, cell, 1, SHORT, 12_400.0, 0.24, 0.032),
                _ => {}
            }
        }
    }
    frames
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pulse_duty_quantization_and_feedback_periods() {
        for (wave, high) in [(PULSE12, 4), (PULSE25, 8), (PULSE50, 16)] {
            let mut osc = Oscillator::new();
            let cycle: Vec<_> = (0..32).map(|_| osc.next(wave, 1 << 27)).collect();
            assert_eq!(cycle.iter().filter(|&&x| x > 0.0).count(), high);
            assert!(cycle.iter().sum::<f32>().abs() < 0.00001);
        }
        let mut osc = Oscillator::new();
        let levels: std::collections::BTreeSet<_> = (0..32)
            .map(|_| osc.next(Wave::Triangle, 1 << 27).to_bits())
            .collect();
        assert_eq!(levels.len(), 16);
        for (tap, period) in [(1, 32767), (6, 93)] {
            let mut osc = Oscillator::new();
            let initial = osc.register;
            let clocks = (1..=32767).find(|_| {
                osc.shift(tap);
                osc.register == initial
            });
            assert_eq!(clocks, Some(period));
        }
    }

    #[test]
    fn sfxr_repeats_bit_for_bit_and_obeys_envelope() {
        for wave in ["triangle", "noise", "pulse12", "pulse25", "pulse50"] {
            let render = || tone(wave, 880.0, 2, 148, 150);
            let pcm = render();
            assert_eq!(pcm.len(), 7200);
            assert_eq!((pcm[0], pcm[7199]), (0.0, 0.0));
            assert!(pcm[96..480].iter().any(|x| x.abs() > 0.9));
            assert!(pcm[7000..].iter().all(|x| x.abs() < 0.03));
            assert!(pcm
                .iter()
                .zip(render())
                .all(|(x, y)| x.to_bits() == y.to_bits()));
        }
    }

    #[test]
    fn isolated_stems_have_zero_endpoints_and_distinct_energy() {
        let song = skip(8000);
        assert_eq!(song.len(), 384000);
        assert_eq!(song.first(), Some(&[0.0; 4]));
        assert_eq!(song.last(), Some(&[0.0; 4]));
        let energy = |lane: usize| song.iter().map(|f| f[lane] * f[lane]).sum::<f32>();
        let energy_by_lane = [0, 1, 2, 3].map(energy);
        assert!(energy_by_lane.iter().all(|&e| e > 1.0));
        assert!(energy(0) + energy(3) > 0.5 * (energy(1) + energy(2)));
        let short = skip(2003);
        assert_eq!(short.len(), 2003 * 48);
        assert_eq!(short.last(), Some(&[0.0; 4]));
    }
}
