// One invocation owns a logical pixel, including all blending and clipping.
// Only the final store converts from byte values to normalized color.
struct Command {
    ctl: vec4i,
    rect: vec4i,
    clip: vec4i,
    src: vec4i,
    mask: vec4i,
}
@group(0) @binding(0) var<storage,read> commands: array<Command>;
@group(0) @binding(1) var<storage,read> pixels: array<u32>;
@group(0) @binding(2) var target_image: texture_storage_2d<rgba8unorm,write>;

fn unpack(v:u32) -> vec3i {
    return vec3i(i32(v&255u), i32((v>>8u)&255u), i32((v>>16u)&255u));
}
fn outside(p:vec2i, rect:vec4i)->bool{
    return any(p < rect.xy) || any(p-rect.xy >= rect.zw);
}
fn paint(c:Command,p:vec2i,size:vec2i,dst:vec3i)->vec3i{
    let op=c.ctl.x;
    let tint=unpack(u32(c.ctl.y));
    let scale=c.ctl.z;
    let mode=c.ctl.w;
    let m=c.mask;
    let dist=abs((p.x-size.x/2)*m.x+(p.y-m.w)*m.y)/256;
    if m.z>0 && dist>=m.z {return dst;}
    let d=p-c.rect.xy;
    let w=c.rect.z;
    let h=c.rect.w;
    switch op {
        case 0: {return tint;}
        case 1, 2: {
            let u=select(d.x,w-1-d.x,c.src.z==1)/scale;
            let i=c.src.x+(d.y/scale)*c.src.y+u;
            let v=pixels[i];
            let alpha=i32(v>>24u);
            if op==2 {
                if alpha>=128 || (mode==1 && d.x>0 && (pixels[i-1]>>24u)>=128u){return tint;}
                return dst;
            }
            if alpha==0 {return dst;}
            var rgb=unpack(v);
            switch mode {
                case 1: {rgb=vec3i((77*rgb.x+150*rgb.y+29*rgb.z)/256);}
                case 2: {rgb=vec3i(255);}
                case 3: {rgb=vec3i(0);}
                default: {}
            }
            return (rgb*alpha+dst*(255-alpha)+vec3i(127))/255;
        }
        case 3: {
            let edge=abs(2*d.y+1-h);
            if abs(2*d.x+1-w)*h+edge*w/3<=w*h{return dst/2;}
        }
        case 4: {
            if mode==0 {return dst*(4-scale)/4;}
            let bayer=array<i32,16>(0,8,2,10,12,4,14,6,3,11,1,9,15,7,13,5);
            if bayer[(p.y%4)*4+p.x%4]<4*scale {return dst/4;}
        }
        case 5: {
            if dist>=m.z-2 {return tint;}
            if (p.x+2*p.y+mode)%17<5 {return tint*3/4;}
            return tint/2;
        }
        case 6: {return dst*(4-(mode+63)/64)/4;}
        case 7: {
            let a=(p-size/2)/2;
            let radius=(size.x+size.y)*(256-mode)/1024;
            if a.x*a.x+a.y*a.y>=radius*radius{return vec3i(0);}
        }
        case 8: {if p.x%16 < mode/16 {return vec3i(0);}}
        default: {}
    }
    return dst;
}
@compute @workgroup_size(8,8)
fn main(@builtin(global_invocation_id) id:vec3u){
    let size=vec2i(textureDimensions(target_image));
    let p=vec2i(id.xy);
    if any(p>=size){return;}
    var rgb=vec3i(0);
    for(var i=0u;i<arrayLength(&commands);i++){
        let cmd=commands[i];
        if outside(p,cmd.rect) || outside(p,cmd.clip){continue;}
        rgb=paint(cmd,p,size,rgb);
    }
    textureStore(target_image,p,vec4f(vec3f(rgb)/255.0,1.0));
}
