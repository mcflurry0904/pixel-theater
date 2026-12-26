//! Headless compute and tightly packed RGBA readback.
use crate::Command;
use anyhow::{bail, ensure, Result};
use pollster::block_on;
use wgpu::{util::DeviceExt, BindingResource, ComputePipeline, ErrorFilter, Extent3d};

pub struct Device {
    pub name: String,
    gpu: wgpu::Device,
    queue: wgpu::Queue,
    compose: ComputePipeline,
    upscale: ComputePipeline,
}

// Turn driver and validation failures into errors the caller can recover from.
// Always unwind all scopes, including when more than one operation failed.
fn checked<T>(gpu: &wgpu::Device, run: impl FnOnce() -> T) -> Result<T> {
    let filters = [
        ErrorFilter::Internal,
        ErrorFilter::OutOfMemory,
        ErrorFilter::Validation,
    ];
    for filter in filters {
        gpu.push_error_scope(filter);
    }
    let result = run();
    let mut error = None;
    for _ in filters {
        error = error.or(block_on(gpu.pop_error_scope()));
    }
    match error {
        Some(e) => Err(e.into()),
        None => Ok(result),
    }
}

fn pipeline(gpu: &wgpu::Device, source: &'static str, label: &'static str) -> ComputePipeline {
    let module = gpu.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some(label),
        source: wgpu::ShaderSource::Wgsl(source.into()),
    });
    gpu.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
        label: Some(label),
        layout: None,
        module: &module,
        entry_point: Some("main"),
        compilation_options: Default::default(),
        cache: None,
    })
}

impl Device {
    pub fn new() -> Result<Self> {
        let descriptor = wgpu::InstanceDescriptor::from_env_or_default();
        let instance = wgpu::Instance::new(&descriptor);
        // Try all hardware devices before a software implementation, including
        // when the preferred device exists but cannot run compute shaders.
        let mut adapters = instance.enumerate_adapters(descriptor.backends);
        adapters.sort_by_key(|a| match a.get_info().device_type {
            wgpu::DeviceType::DiscreteGpu => 0,
            wgpu::DeviceType::IntegratedGpu => 1,
            wgpu::DeviceType::Cpu => 3,
            _ => 2,
        });
        ensure!(!adapters.is_empty(), "no headless wgpu adapters");
        let mut errors = Vec::new();
        for adapter in adapters {
            let info = adapter.get_info();
            match Self::open(adapter) {
                Ok(device) => return Ok(device),
                Err(e) => errors.push(format!("{} ({:?}) {e:#}", info.name, info.backend)),
            }
        }
        bail!("wgpu unavailable: {}", errors.join(", "))
    }

    fn open(adapter: wgpu::Adapter) -> Result<Self> {
        let info = adapter.get_info();
        ensure!(
            adapter
                .get_downlevel_capabilities()
                .flags
                .contains(wgpu::DownlevelFlags::COMPUTE_SHADERS),
            "compute shaders unavailable"
        );
        let desc = wgpu::DeviceDescriptor {
            required_limits: wgpu::Limits::downlevel_defaults().using_resolution(adapter.limits()),
            ..Default::default()
        };
        let (gpu, queue) = block_on(adapter.request_device(&desc, None))?;
        let compose = checked(&gpu, || {
            pipeline(&gpu, include_str!("pass1.wgsl"), "compose")
        })?;
        let upscale = checked(&gpu, || {
            pipeline(&gpu, include_str!("upscale.wgsl"), "upscale")
        })?;
        Ok(Self {
            name: format!(
                "{} ({:?}, {:?}) {}",
                info.name, info.backend, info.device_type, info.driver_info
            ),
            gpu,
            queue,
            compose,
            upscale,
        })
    }

    fn texture(&self, size: Extent3d) -> wgpu::Texture {
        self.gpu.create_texture(&wgpu::TextureDescriptor {
            label: None,
            size,
            mip_level_count: 1,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::Rgba8Unorm,
            usage: wgpu::TextureUsages::STORAGE_BINDING
                | wgpu::TextureUsages::TEXTURE_BINDING
                | wgpu::TextureUsages::COPY_SRC,
            view_formats: &[],
        })
    }

    fn dispatch<const N: usize>(
        &self,
        encoder: &mut wgpu::CommandEncoder,
        pipeline: &ComputePipeline,
        size: Extent3d,
        resources: [BindingResource; N],
    ) {
        let mut binding = 0;
        let entries = resources.map(|resource| {
            let entry = wgpu::BindGroupEntry { binding, resource };
            binding += 1;
            entry
        });
        let group = self.gpu.create_bind_group(&wgpu::BindGroupDescriptor {
            label: None,
            layout: &pipeline.get_bind_group_layout(0),
            entries: &entries,
        });
        let mut pass = encoder.begin_compute_pass(&Default::default());
        pass.set_pipeline(pipeline);
        pass.set_bind_group(0, &group, &[]);
        pass.dispatch_workgroups(size.width.div_ceil(8), size.height.div_ceil(8), 1);
    }

    pub fn render(
        &mut self,
        size: [i32; 2],
        scale: u32,
        commands: &[Command],
        pixels: &[u32],
    ) -> Result<Vec<u8>> {
        let limits = self.gpu.limits();
        ensure!(
            scale > 0
                && size
                    .iter()
                    .all(|&n| n > 0 && n as u32 <= limits.max_texture_dimension_2d / scale),
            "frame exceeds adapter texture limits"
        );
        let logical = Extent3d {
            width: size[0] as u32,
            height: size[1] as u32,
            depth_or_array_layers: 1,
        };
        let output = Extent3d {
            width: logical.width * scale,
            height: logical.height * scale,
            ..logical
        };
        let row = output.width * 4;
        let pitch = row.next_multiple_of(wgpu::COPY_BYTES_PER_ROW_ALIGNMENT);
        let len = u64::from(pitch) * u64::from(output.height);
        ensure!(
            len <= limits.max_buffer_size,
            "readback exceeds adapter buffer limit"
        );
        let inputs: [&[u8]; 2] = [bytemuck::cast_slice(commands), bytemuck::cast_slice(pixels)];
        ensure!(
            inputs.iter().all(
                |b| !b.is_empty() && b.len() <= limits.max_storage_buffer_binding_size as usize
            ),
            "invalid storage buffer size"
        );

        let readback = checked(&self.gpu, || {
            let mut encoder = self.gpu.create_command_encoder(&Default::default());
            // Both slices consist of whole u32s, so their initialized buffers
            // have no tail padding and WGSL arrayLength sees the exact count.
            let [ops, atlas] = inputs.map(|contents| {
                self.gpu
                    .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: None,
                        contents,
                        usage: wgpu::BufferUsages::STORAGE,
                    })
            });
            let canvas = self.texture(logical);
            let view = canvas.create_view(&Default::default());
            self.dispatch(
                &mut encoder,
                &self.compose,
                logical,
                [
                    ops.as_entire_binding(),
                    atlas.as_entire_binding(),
                    BindingResource::TextureView(&view),
                ],
            );

            // Encoders consuming logical frames need no intermediate copy.
            let result = if scale == 1 {
                canvas
            } else {
                let enlarged = self.texture(output);
                self.dispatch(
                    &mut encoder,
                    &self.upscale,
                    output,
                    [
                        BindingResource::TextureView(&view),
                        BindingResource::TextureView(&enlarged.create_view(&Default::default())),
                    ],
                );
                enlarged
            };
            let buffer = self.gpu.create_buffer(&wgpu::BufferDescriptor {
                label: None,
                size: len,
                mapped_at_creation: false,
                usage: wgpu::BufferUsages::MAP_READ | wgpu::BufferUsages::COPY_DST,
            });
            encoder.copy_texture_to_buffer(
                result.as_image_copy(),
                wgpu::TexelCopyBufferInfo {
                    buffer: &buffer,
                    layout: wgpu::TexelCopyBufferLayout {
                        offset: 0,
                        bytes_per_row: Some(pitch),
                        rows_per_image: None,
                    },
                },
                output,
            );
            self.queue.submit([encoder.finish()]);
            buffer
        })?;
        let slice = readback.slice(..);
        let (send, recv) = std::sync::mpsc::channel();
        slice.map_async(wgpu::MapMode::Read, move |r| {
            let _ = send.send(r);
        });
        self.gpu.poll(wgpu::Maintain::Wait);
        recv.recv()??;
        let mut rgba = Vec::with_capacity(row as usize * output.height as usize);
        for line in slice.get_mapped_range().chunks_exact(pitch as usize) {
            rgba.extend_from_slice(&line[..row as usize]);
        }
        readback.unmap();
        Ok(rgba)
    }
}
