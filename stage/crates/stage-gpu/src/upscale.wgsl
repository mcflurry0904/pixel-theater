@group(0) @binding(0) var logical: texture_2d<f32>;
@group(0) @binding(1) var output_frame: texture_storage_2d<rgba8unorm, write>;

@compute @workgroup_size(8, 8)
fn main(@builtin(global_invocation_id) id: vec3<u32>) {
    let extent = textureDimensions(output_frame);
    if any(id.xy >= extent) { return; }
    let scale = extent / textureDimensions(logical, 0);
    let color = textureLoad(logical, vec2<i32>(id.xy / scale), 0);
    textureStore(output_frame, vec2<i32>(id.xy), color);
}
