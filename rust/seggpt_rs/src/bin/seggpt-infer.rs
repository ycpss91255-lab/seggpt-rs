use image::{GrayImage, RgbImage};
use seggpt_rs::{Input, Mode, Pixels};

mod runtime_options;
use runtime_options::RuntimeEp;
use std::{
    env,
    error::Error,
    io::{self, Write},
    path::PathBuf,
    process::ExitCode,
};

const USAGE: &str = "Usage: seggpt-infer MODEL_DIR TARGET OUTPUT REF MASK [REF MASK ...]
Run FP32 instance segmentation. Images and masks use PNG.
MODEL_DIR must contain instance_nN.onnx for N reference pairs.
  --ep cpu|cuda       Select ONNX Runtime execution provider (default: cuda).
  --tensorrt-context  Load a prebuilt instance_nN_ctx.onnx and its relative engine.
  --measure           Report IDLE / INFER / DONE and wait for RUN / EXIT on stdin.";

type Result<T> = std::result::Result<T, Box<dyn Error + Send + Sync>>;

fn rgb_input<'a>(image: &'a RgbImage, shape: &'a [usize; 3]) -> Input<'a> {
    Input {
        shape,
        data: Pixels::U8(image.as_raw()),
    }
}

fn rgb_shape(image: &RgbImage) -> [usize; 3] {
    [image.height() as usize, image.width() as usize, 3]
}

fn checkpoint(event: &str, signal: &str) -> Result<()> {
    println!("{event}");
    io::stdout().flush()?;
    let mut line = String::new();
    io::stdin().read_line(&mut line)?;
    if line.trim_end() != signal {
        return Err(format!("expected {signal} after {event}").into());
    }
    Ok(())
}

fn infer(args: &[PathBuf], backend: RuntimeEp, measure: bool) -> Result<()> {
    let target = image::open(&args[1])?.into_rgb8();
    let target_shape = rgb_shape(&target);
    let mut images = Vec::new();
    let mut masks = Vec::new();
    for pair in args[3..].chunks_exact(2) {
        images.push(image::open(&pair[0])?.into_rgb8());
        masks.push(image::open(&pair[1])?.into_luma8());
    }
    let image_shapes: Vec<_> = images.iter().map(rgb_shape).collect();
    let mask_shapes: Vec<_> = masks
        .iter()
        .map(|mask| [mask.height() as usize, mask.width() as usize])
        .collect();
    let refs: Vec<_> = images
        .iter()
        .zip(&image_shapes)
        .map(|(image, shape)| rgb_input(image, shape))
        .collect();
    let masks: Vec<_> = masks
        .iter()
        .zip(&mask_shapes)
        .map(|(mask, shape)| Input {
            shape,
            data: Pixels::U8(mask.as_raw()),
        })
        .collect();
    let mut model = backend.model(&args[0]);
    if measure {
        model.prepare(Mode::Instance, refs.len())?;
        checkpoint("IDLE", "RUN")?;
        println!("INFER");
        io::stdout().flush()?;
    }
    let result = model.infer(
        rgb_input(&target, &target_shape),
        &refs,
        &masks,
        Mode::Instance,
        None,
    )?;
    if measure {
        checkpoint("DONE", "EXIT")?;
    }
    let pixels = result
        .mask
        .into_iter()
        .map(|foreground| u8::from(foreground) * 255)
        .collect();
    let output = GrayImage::from_raw(target.width(), target.height(), pixels)
        .ok_or("unexpected mask dimensions")?;
    output.save_with_format(&args[2], image::ImageFormat::Png)?;
    println!("inference_latency_ms={:.3}", result.inference_latency_ms);
    Ok(())
}

fn run() -> Result<ExitCode> {
    let mut args = env::args_os().skip(1).peekable();
    let mut backend = None;
    let mut measure = false;
    while let Some(flag) = args.peek() {
        if flag == "--tensorrt-context" {
            RuntimeEp::select(&mut backend, RuntimeEp::TensorRtContext)?;
        } else if flag == "--ep" {
            args.next();
            let selected = args.next();
            RuntimeEp::select(
                &mut backend,
                RuntimeEp::parse_ep(selected.as_deref().and_then(|value| value.to_str()))?,
            )?;
            continue;
        } else if flag == "--measure" {
            measure = true;
        } else {
            break;
        }
        args.next();
    }
    let args: Vec<PathBuf> = args.map(PathBuf::from).collect();
    if args.len() == 1 && (args[0].as_os_str() == "--help" || args[0].as_os_str() == "-h") {
        println!("{USAGE}");
        return Ok(ExitCode::SUCCESS);
    }
    if args.len() < 5 || args.len().is_multiple_of(2) {
        eprintln!("{USAGE}");
        return Ok(ExitCode::from(2));
    }
    let backend = backend.unwrap_or(RuntimeEp::Cuda);
    backend.configure_process();
    if let Err(error) = infer(&args, backend, measure) {
        eprintln!("{error}");
        return Ok(ExitCode::FAILURE);
    }
    Ok(ExitCode::SUCCESS)
}

fn main() -> ExitCode {
    run().unwrap_or_else(|error| {
        eprintln!("{error}");
        ExitCode::from(2)
    })
}
