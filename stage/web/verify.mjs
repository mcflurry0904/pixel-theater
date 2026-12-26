// Run from stage/ after building web/pkg and the release CLI.
import * as stage from './pkg/stage_wasm.js';
import {readFileSync, mkdtempSync, rmSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import {deepStrictEqual, equal} from 'node:assert';
import {createHash} from 'node:crypto';

stage.initSync({module:readFileSync('web/pkg/stage_wasm_bg.wasm')});
const file = 'fixtures/timeline.json';
stage.load_timeline(readFileSync(file, 'utf8'));
for (const path of stage.asset_paths()) stage.set_asset(path, readFileSync('fixtures/' + path));
deepStrictEqual(Array.from(stage.frame_size()),[240,179]);
const temp = mkdtempSync('target/parity-');
const run = (action, out, ...args) => execFileSync('target/release/stage-cli',
    [action, file, '--out', temp + '/' + out, ...args]);
const decode = (out,...args) => execFileSync('ffmpeg',
    ['-v','error','-i',temp+'/'+out,...args,'pipe:1'], {maxBuffer: 8000000});
function match(a,b,label) {
    equal(a.length,b.length);
    const sha = bytes => createHash('sha256').update(bytes).digest('hex');
    equal(sha(a),sha(b),label);
    console.log(label,sha(a));
}
try {
    for (const t of [800,1640,1950,2500,3300]) {
        run('render-frame','f.png','--at-ms',String(t));
        match(stage.render_frame_at(t),decode('f.png','-f','rawvideo','-pix_fmt','rgba'),t+'ms');
    }
    run('render-audio','a.wav');
    const pcm=stage.render_audio_pcm();
    equal(pcm.length, stage.duration_ms()*stage.sample_rate()/1000*2);
    const s16 = Buffer.alloc(pcm.length*2);
    pcm.forEach((x,i)=>s16.writeInt16LE(Math.sign(x)*Math.round(Math.abs(Math.fround(x*32767))),2*i));
    match(s16,decode('a.wav','-f','s16le'),'stereo s16');
} finally {
    rmSync(temp,{recursive:true,force:true});
}
