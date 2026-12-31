use super::*;
use serde_json::json;
fn playback(beats: Value) -> Mixer {
    let data = json!({"scenes":[{"beats":beats}],"assets":{
        "a:s":{"kind":"sfx","source_type":"synth_sfxr","duration_ms":150,"sfxr":{"waveform":"triangle","frequency_hz":880,"attack_ms":2,"decay_ms":148}},
        "a:m":{"kind":"bgm","source_type":"synth_bgm","duration_ms":8000,"loop":true,
            "bgm":{"track_id":"skip","channels":CHANNELS}}
    }});
    let t = Timeline::load(&data.to_string()).unwrap();
    Mixer::new(&t, |_| panic!()).unwrap()
}
fn energy(pcm: &[Stereo]) -> f32 {
    pcm.iter().map(|v| v[0] * v[0]).sum::<f32>() / pcm.len() as f32
}
#[test]
fn recipe_is_repeatable_and_seekable() {
    let beats = json!([{"duration_ms":180,"events":[{"type":"sfx","start_ms":10,"asset":"a:s"}]}]);
    let mix = playback(beats.clone());
    let a = mix.pcm();
    assert_eq!(a, playback(beats).pcm());
    assert!(energy(&a) > 0.001);
    let mut block = [[0.; 2]; 513];
    mix.render(789, &mut block);
    assert_eq!(block, a[789..1302]);
}
#[test]
fn stems_restore_phase_then_cut() {
    let mut b = json!({"initial":{"bgm":"a:m","bgm_offset_ms":440,"bgm_mix":{"gain":100,"mute_channels":[]}},"duration_ms":300,"events":[]});
    let live = b.clone();
    b["events"] =
        json!([{"type":"bgm_mix","start_ms":0,"mute_channels":["lead","noise"],"fade_ms":15}]);
    let mut cut = live.clone();
    cut["events"] = json!([{"type":"bgm_stop","start_ms":150,"hard_cut":true}]);
    let pcm = playback(json!([live, b, live, cut])).pcm();
    let n = samples(300);
    let full = energy(&pcm[..n]);
    let muted = energy(&pcm[n..n * 2]);
    eprintln!("full={full:.6} muted={muted:.6}");
    assert!(muted < full * 0.85 && muted > 0.);
    assert_eq!(&pcm[..n], &pcm[2 * n..3 * n]);
    let stop = 3 * n + samples(150);
    assert!(pcm[stop..stop + 96].iter().any(|x| x[0] != 0.));
    assert!(pcm[stop + 96..].iter().all(|x| *x == [0.; 2]));
    assert!(pcm[stop + 95][0].abs() < 0.01);
    assert!((pcm[stop][0] - pcm[samples(150)][0]).abs() < 0.00001);
}
#[test]
fn mix_takeover_is_continuous_and_file_gain_is_independent() {
    let mut mix = Mix::default();
    let a = mix.set(
        Fade::FULL,
        &json!({"gain":50,"mute_channels":["noise"],"fade_ms":100}),
        0,
    );
    let b = mix.set(a, &json!({"gain":100,"fade_ms":200}), 2400);
    assert_eq!(b.at(2400), [0.75, 0.75, 0.75, 0.5, 0.75]);
    assert_eq!(b.at(12000), [1., 1., 1., 0., 1.]);
}
fn voice(color: &str, suffix: &str, stop: u64) -> Vec<Stereo> {
    playback(json!([{"duration_ms":700,"initial":{"entities":{"a":{"id":"a","voice_blip":{
        "waveform":"pulse50","base_hz":400,"attack_ms":2,"decay_ms":200,"emotion_mod":true}}}},
        "events":[{"type":"say","entity":"a","start_ms":0,"end_ms":stop,"cps":5,"rich_text_spans":[
            {"type":"text","text":"声","color":color},{"type":"pause","duration_ms":100},{"type":"text","text":suffix}]}]}])).pcm()
}
#[test]
fn pitch_waveform_and_silence_windows() {
    let red = voice("red", "。", 500);
    let quiet = voice("muted", "。", 500);
    let q = voice("red", "？", 500);
    let frequency = |p: &[Stereo]| {
        p[..4800]
            .windows(2)
            .filter(|x| x[0][0] <= 0. && x[1][0] > 0.)
            .count() as i32
            * 10
    };
    let f = [frequency(&red), frequency(&quiet), frequency(&q)];
    eprintln!("red/muted/question Hz {f:?}");
    for (hz, want) in f.into_iter().zip([600, 200, 750]) {
        assert!((hz - want).abs() <= 20);
    }
    let rising = |p: &[Stereo]| p[..4800].iter().filter(|x| x[0] > 0.).count();
    assert!(rising(&red) < rising(&quiet) / 2);
    assert!(energy(&red) > energy(&quiet));
    assert!(q[samples(100)..].iter().all(|s| *s == [0.; 2]));
    let interrupted = voice("red", "声", 57);
    assert!(energy(&interrupted[..samples(57)]) > 0.);
    assert!(interrupted[samples(57)..].iter().all(|s| *s == [0.; 2]));
}

#[test]
fn hard_cut_can_cross_a_beat_but_never_restarts_a_finished_file() {
    use std::io::Cursor;
    let mut bytes = Cursor::new(Vec::new());
    let mut writer = hound::WavWriter::new(
        &mut bytes,
        hound::WavSpec {
            channels: 1,
            sample_rate: RATE,
            bits_per_sample: 16,
            sample_format: hound::SampleFormat::Int,
        },
    )
    .unwrap();
    for _ in 0..samples(10) {
        writer.write_sample(8192i16).unwrap();
    }
    writer.finalize().unwrap();
    for (looped, stop, expected_end) in [(false, 10, 10), (false, 9, 10), (true, 9, 11)] {
        let data = json!({"scenes":[{"beats":[
            {"duration_ms": stop, "initial":{"bgm":"a:m"}, "events":[
                {"type":"bgm_mix","start_ms":5,"gain":50,"fade_ms":2},
                {"type":"bgm_stop","start_ms":stop,"hard_cut":true}
            ]},
            {"duration_ms": 5,"events":[]}
        ]}],"assets":{
            "a:m":{"kind":"bgm","path":"note.wav","source_type":"file","duration_ms":10,"loop":looped}
        }});
        let timeline = Timeline::load(&data.to_string()).unwrap();
        let pcm = Mixer::new(&timeline, |_| Ok(bytes.get_ref().clone()))
            .unwrap()
            .pcm();
        let end = samples(expected_end);
        assert!(pcm[end - 1][0] > 0.);
        assert!(pcm[end..].iter().all(|v| *v == [0.; 2]));
    }
}

#[test]
fn referenced_blips_obey_interval_and_gaps() {
    let beats = json!([{"duration_ms":500,
        "initial":{"entities":{"a":{"voice_blip":{"asset":"a:s","interval_ms":180}}}},
        "events":[{"type":"say","entity":"a","start_ms":0,"end_ms":500,"cps":10,
        "rich_text_spans":[{"type":"text","text":"甲乙"},{"type":"pause","duration_ms":100},
                           {"type":"text","text":" 丙"}]}]}]);
    let pcm = playback(beats).pcm();
    assert!(energy(&pcm[..samples(100)]) > 0.001);
    assert_eq!(energy(&pcm[samples(100)..samples(400)]), 0.);
    assert!(energy(&pcm[samples(400)..]) > 0.001);
}

#[test]
fn missing_tune_is_not_replaced() {
    let data = json!({"scenes":[{"beats":[{"duration_ms":100,"initial":{"bgm":"a:m"}}]}],
        "assets":{"a:m":{"kind":"bgm","duration_ms":8000,"source_type":"synth_bgm",
        "bgm":{"track_id":"missing","channels":["lead"]}}}});
    let t = Timeline::load(&data.to_string()).unwrap();
    let err = Mixer::new(&t, |_| panic!()).err().unwrap();
    assert!(err.to_string().contains("missing built-in track"));
}

#[test]
fn wav_phase_and_looping_effects_cross_scene_boundaries() {
    let mut bytes = std::io::Cursor::new(Vec::new());
    let mut writer = hound::WavWriter::new(
        &mut bytes,
        hound::WavSpec {
            channels: 1,
            sample_rate: RATE,
            bits_per_sample: 16,
            sample_format: hound::SampleFormat::Int,
        },
    )
    .unwrap();
    for i in 0..samples(10) {
        writer.write_sample((i as i16) * 30).unwrap();
    }
    writer.finalize().unwrap();
    let asset =
        json!({"kind":"bgm","duration_ms":10,"loop":true,"source_type":"file","path":"a.wav"});
    let render = |events: Value, initial: Value| {
        let data = json!({"asset_packs":[{"pack_id":"p","manifest":"media/manifest.json"}],
            "assets":{"p:m":asset,"p:s":{"kind":"sfx","duration_ms":10,"loop":true,"source_type":"file","path":"a.wav"}},
            "scenes":[{"beats":[{"duration_ms":14,"events":events,"initial":initial}],"transition_out":{"duration_ms":2}},
                {"transition_in":{"duration_ms":3},"beats":[{"duration_ms":1}]}]});
        let t = Timeline::load(&data.to_string()).unwrap();
        Mixer::new(&t, |path| {
            assert_eq!(path, "media/a.wav");
            Ok(bytes.get_ref().clone())
        })
        .unwrap()
        .pcm()
    };
    let base = render(json!([]), json!({"bgm":"p:m"}));
    let shifted = render(
        json!([{"type":"bgm_mix","start_ms":0,"mute_channels":CHANNELS}]),
        json!({"bgm":"p:m","bgm_offset_ms":3}),
    );
    assert_eq!(&base[samples(3)..samples(17)], &shifted[..samples(14)]);
    for persist in [false, true] {
        let sfx = render(
            json!([{"type":"sfx","start_ms":0,"loop":true,"asset":"p:s","persist_across_scenes":persist}]),
            json!({}),
        );
        let end = samples(if persist { 19 } else { 16 });
        assert_eq!(&base[..end], &sfx[..end]);
        assert_eq!(energy(&sfx[end..]), 0.);
    }
}

#[test]
fn truncated_voice_fades_out_at_tail() {
    let interrupted = voice("red", "声", 57);
    let end = samples(57);
    assert!(energy(&interrupted[..end]) > 0.);
    assert!(interrupted[end - 1][0].abs() < 0.001);
    assert!(interrupted[end..].iter().all(|s| *s == [0.; 2]));
}

#[test]
fn bgm_stop_soft_fade_vs_hard_cut() {
    let stop = json!({"duration_ms":300,"initial":{"bgm":"a:m","bgm_mix":{"gain":100,"mute_channels":[]}},
        "events":[{"type":"bgm_stop","start_ms":50,"hard_cut":false}]});
    let pcm = playback(json!([stop])).pcm();
    let at = samples(50);
    let fade_end = at + samples(150);
    assert!(energy(&pcm[at..fade_end]) > 0.);
    assert!(pcm[fade_end - 1][0].abs() < 0.01);
    assert!(pcm[fade_end..].iter().all(|s| *s == [0.; 2]));
}
