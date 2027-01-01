//! 稽核模式專用：在註冊執行提供者時，讀出實際傳給 ORT 的選項結構。

use super::counts;
use ort::sys;
use serde_json::{json, Map, Value};
use std::ffi::{c_char, CStr, CString};
use std::ptr;
use std::sync::{Mutex, OnceLock};

static ORIGINAL: OnceLock<sys::OrtApi> = OnceLock::new();
static OPTIONS: Mutex<Vec<(String, Value)>> = Mutex::new(Vec::new());

type Reader<T> = unsafe extern "system" fn(
    *const T,
    *mut sys::OrtAllocator,
    *mut *mut c_char,
) -> sys::OrtStatusPtr;

unsafe fn record<T>(
    api: &sys::OrtApi,
    provider: &str,
    read: Reader<T>,
    value: *const T,
) -> sys::OrtStatusPtr {
    let mut allocator = ptr::null_mut();
    let status = (api.GetAllocatorWithDefaultOptions)(&mut allocator);
    if !status.0.is_null() {
        return status;
    }
    let mut text = ptr::null_mut();
    let status = read(value, allocator, &mut text);
    if !status.0.is_null() {
        return status;
    }
    let parsed: Map<String, Value> = counts::options(&CStr::from_ptr(text).to_string_lossy())
        .into_iter()
        .map(|(key, value)| (key, json!(value)))
        .collect();
    OPTIONS
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
        .push((provider.into(), Value::Object(parsed)));
    (api.AllocatorFree)(allocator, text.cast())
}

unsafe extern "system" fn append_cuda(
    session: *mut sys::OrtSessionOptions,
    options: *const sys::OrtCUDAProviderOptionsV2,
) -> sys::OrtStatusPtr {
    let api = ORIGINAL.get().expect("攔截前已保存 ORT API");
    let read = api.GetCUDAProviderOptionsAsString;
    let status = record(api, "CUDAExecutionProvider", read, options);
    if !status.0.is_null() {
        return status;
    }
    (api.SessionOptionsAppendExecutionProvider_CUDA_V2)(session, options)
}

unsafe extern "system" fn append_tensorrt(
    session: *mut sys::OrtSessionOptions,
    options: *const sys::OrtTensorRTProviderOptionsV2,
) -> sys::OrtStatusPtr {
    let api = ORIGINAL.get().expect("攔截前已保存 ORT API");
    let read = api.GetTensorRTProviderOptionsAsString;
    let status = record(api, "TensorrtExecutionProvider", read, options);
    if !status.0.is_null() {
        return status;
    }
    (api.SessionOptionsAppendExecutionProvider_TensorRT_V2)(session, options)
}

/// 須在使用其他 ORT API 前呼叫。載入的函式庫與 `ort` 相同，只替換註冊函式。
pub fn install() -> super::Result<()> {
    let path = CString::new(std::env::var("ORT_DYLIB_PATH")?)?;
    // 函式庫由 dlopen 保持載入到程序結束，API 表與函式指標因此持續有效。
    let api = unsafe {
        let library = libc::dlopen(path.as_ptr(), libc::RTLD_NOW | libc::RTLD_LOCAL);
        if library.is_null() {
            return Err("無法載入 ORT 函式庫".into());
        }
        let symbol = libc::dlsym(library, c"OrtGetApiBase".as_ptr());
        if symbol.is_null() {
            return Err("ORT 函式庫缺少 OrtGetApiBase".into());
        }
        let base: unsafe extern "C" fn() -> *const sys::OrtApiBase = std::mem::transmute(symbol);
        ((*base()).GetApi)(sys::ORT_API_VERSION)
            .as_ref()
            .ok_or("ORT 不支援此 API 版本")?
            .clone()
    };
    let mut hooked = api.clone();
    hooked.SessionOptionsAppendExecutionProvider_CUDA_V2 = append_cuda;
    hooked.SessionOptionsAppendExecutionProvider_TensorRT_V2 = append_tensorrt;
    if ORIGINAL.set(api).is_err() || !ort::set_api(hooked) {
        return Err("稽核須在 ORT 初始化前安裝".into());
    }
    Ok(())
}

pub fn provider_options() -> Value {
    Value::Object(
        OPTIONS
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .iter()
            .cloned()
            .collect(),
    )
}

pub fn build_info() -> String {
    // ORT 回傳靜態字串，呼叫者不釋放。
    unsafe { CStr::from_ptr((ort::api().GetBuildInfoString)()) }
        .to_string_lossy()
        .into_owned()
}
