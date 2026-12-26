//! Memory-only input for external audio. No filesystem or playback device required.
use std::{
    io::{Cursor, ErrorKind},
    sync::Arc,
};

use anyhow::{ensure, Context, Result};
use rustysynth::{SoundFont, Synthesizer, SynthesizerSettings};
use symphonia::core::{
    audio::{Channels, SampleBuffer},
    errors::Error,
    formats::FormatOptions,
    io::MediaSourceStream,
    probe::Hint,
};

const RATE: u64 = crate::RATE as u64;

/// Explicit host extension for caller-supplied SF2 timbres. The caller controls
/// notes and `Synthesizer::render` produces planar stereo PCM at the mix rate.
/// The timeline player never interprets an instrument bank as an audio event.
pub fn soundfont(bytes: &[u8]) -> Result<Synthesizer> {
    let bank = Arc::new(SoundFont::new(&mut Cursor::new(bytes))?);
    let mut settings = SynthesizerSettings::new(RATE as i32);
    settings.enable_reverb_and_chorus = false;
    Ok(Synthesizer::new(&bank, &settings)?)
}

/// Decode WAV PCM or Ogg Vorbis, accounting for codec delay and end padding.
pub fn decode(bytes: Vec<u8>) -> Result<Vec<[f32; 2]>> {
    let input = MediaSourceStream::new(Box::new(Cursor::new(bytes)), Default::default());
    let opts = FormatOptions {
        enable_gapless: true,
        ..Default::default()
    };
    let mut format = symphonia::default::get_probe()
        .format(&Hint::new(), input, &opts, &Default::default())?
        .format;
    let track = format.default_track().context("missing audio track")?;
    let track_id = track.id;
    let duration = track.codec_params.n_frames.filter(|n| *n > 0);
    let mut decoder =
        symphonia::default::get_codecs().make(&track.codec_params, &Default::default())?;
    let mut input_rate = None;
    let mut pcm = Vec::new();
    loop {
        let packet = match format.next_packet() {
            Ok(p) => p,
            Err(Error::IoError(e)) if e.kind() == ErrorKind::UnexpectedEof => break,
            Err(err) => return Err(err.into()),
        };
        if packet.track_id() != track_id {
            continue;
        }
        let data = decoder.decode(&packet)?;
        let spec = *data.spec();
        ensure!(
            spec.rate != 0 && !spec.channels.is_empty(),
            "invalid audio format"
        );
        ensure!(
            *input_rate.get_or_insert(spec.rate) == spec.rate,
            "sample rate changed during playback"
        );
        let mut samples = SampleBuffer::<f32>::new(data.frames() as u64, spec);
        samples.copy_interleaved_ref(data);
        for frame in samples.samples().chunks_exact(spec.channels.count()) {
            let stereo = match frame {
                [a] => [*a; 2],
                [l, r] => [*l, *r],
                _ => downmix(spec.channels, frame),
            };
            ensure!(stereo.iter().all(|v| v.is_finite()), "non-finite audio");
            pcm.push(stereo);
        }
    }
    // Single-page Vorbis streams can decode one padded final block even
    // with gapless enabled. Cap it at the declared end granule before resampling.
    if let Some(frames) = duration {
        pcm.truncate(usize::try_from(frames)?);
    }
    ensure!(!pcm.is_empty(), "empty audio stream");
    let rate = input_rate.context("missing sample rate")? as u64;
    if rate == RATE {
        return Ok(pcm);
    }

    // Index the source by absolute output frame, without rounding packet boundaries.
    let count = (pcm.len() as u64 * RATE + rate / 2) / rate;
    let mut result = Vec::with_capacity(usize::try_from(count)?);
    for i in 0..count {
        let pos = i * rate;
        let index = (pos / RATE) as usize;
        let mix = (pos % RATE) as f32 / RATE as f32;
        let a = pcm[index];
        let b = pcm[(index + 1).min(pcm.len() - 1)];
        result.push(std::array::from_fn(|c| a[c] + (b[c] - a[c]) * mix));
    }
    Ok(result)
}

// Fold the complete multichannel mix to stereo without isolating stems.
fn downmix(layout: Channels, frame: &[f32]) -> [f32; 2] {
    use std::f32::consts::FRAC_1_SQRT_2 as SIDE;
    let mut pair = [0.0; 2];
    let mut gain = [0.0; 2];
    for (ch, sample) in layout.iter().zip(frame) {
        let weights = match ch {
            Channels::FRONT_LEFT => [1.0, 0.0],
            Channels::FRONT_RIGHT => [0.0, 1.0],
            Channels::REAR_LEFT | Channels::SIDE_LEFT => [SIDE, 0.0],
            Channels::REAR_RIGHT | Channels::SIDE_RIGHT => [0.0, SIDE],
            Channels::LFE1 | Channels::LFE2 => [0.5; 2],
            _ => [SIDE; 2],
        };
        for i in 0..2 {
            pair[i] += weights[i] * sample;
            gain[i] += weights[i];
        }
    }
    pair.map(|v| v / gain[0].max(gain[1]).max(1.0))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wav_mono_interpolation_and_stereo_order() {
        for (channels, sample_rate) in [(1, 24_000), (2, 48_000)] {
            let mut buffer = Cursor::new(Vec::new());
            let spec = hound::WavSpec {
                channels,
                sample_rate,
                bits_per_sample: 16,
                sample_format: hound::SampleFormat::Int,
            };
            let mut writer = hound::WavWriter::new(&mut buffer, spec).unwrap();
            for v in [0i16, 16_384, 0, -16_384] {
                writer.write_sample(v).unwrap();
            }
            writer.finalize().unwrap();
            let data = decode(buffer.into_inner()).unwrap();
            if channels == 1 {
                assert_eq!(data.len(), 8);
                assert_eq!(data[1], [0.25, 0.25]);
                assert_eq!(data[7], [-0.5, -0.5]);
            } else {
                assert_eq!(data, [[0.0, 0.5], [0.0, -0.5]]);
            }
        }
    }

    #[test]
    #[cfg(not(target_arch = "wasm32"))]
    fn ogg_vorbis_resamples_across_packet_boundaries() {
        let encoded = std::process::Command::new("ffmpeg")
            .args([
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:sample_rate=44100:duration=1",
                "-c:a",
                "libvorbis",
                "-f",
                "ogg",
                "pipe:1",
            ])
            .output()
            .unwrap();
        assert!(
            encoded.status.success(),
            "{}",
            String::from_utf8_lossy(&encoded.stderr)
        );
        let pcm = decode(encoded.stdout).unwrap();
        assert_eq!(pcm.len(), 48_000);
        assert!(pcm.iter().all(|[a, b]| a == b));
        assert!(pcm.iter().any(|[a, _]| a.abs() > 0.1));
    }

    #[test]
    fn unrecognized_bytes_fail() {
        assert!(decode(vec![0; 32]).is_err());
        assert!(soundfont(&[0; 32]).is_err());
    }
}
