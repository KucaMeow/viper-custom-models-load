//! Zero-syscall, zero-TLS, zero-lock x64 VEH memory reader & writer for hot-path game introspection.
//!
//! Replaces `ReadProcessMemory` / `WriteProcessMemory` / `VirtualQuery` kernel transitions on
//! hot paths.
//! Installed once in `register()` via PEB-resolved `AddVectoredExceptionHandler(1, ...)` and
//! removed cleanly in `on_unload()` via `RemoveVectoredExceptionHandler` (ZERO static imports!).

use core::sync::atomic::{AtomicU64, AtomicUsize, Ordering};

static VEH_HANDLE: AtomicUsize = AtomicUsize::new(0);
static FAULT_COUNT: AtomicU64 = AtomicU64::new(0);

#[inline]
pub fn valid_range(addr: usize, len: usize) -> bool {
    addr >= 0x1_0000
        && addr < 0x0000_7FFF_FFFF_FFFF
        && addr.checked_add(len).is_some_and(|e| e <= 0x0000_7FFF_FFFF_FFFF)
}

#[cfg(all(target_os = "windows", target_arch = "x86_64"))]
mod win64 {
    use super::*;
    use core::ffi::c_void;
    use viper_rt::win32;

    const EXCEPTION_ACCESS_VIOLATION: u32 = 0xC000_0005;
    const EXCEPTION_IN_PAGE_ERROR: u32 = 0xC000_0006;
    const EXCEPTION_CONTINUE_SEARCH: i32 = 0;
    const EXCEPTION_CONTINUE_EXECUTION: i32 = -1;
    const CONTEXT_RIP_OFFSET: usize = 0xF8;

    type FnAddVeh = unsafe extern "system" fn(u32, usize) -> usize;
    type FnRemoveVeh = unsafe extern "system" fn(usize) -> u32;

    core::arch::global_asm!(
        ".globl cpl_try_copy_bytes",
        ".globl cpl_try_copy_start",
        ".globl cpl_try_copy_end",
        ".globl cpl_try_copy_fault",
        ".p2align 4",
        // rcx = dst, rdx = src, r8 = len -> eax = 1 on success, 0 on AV
        "cpl_try_copy_bytes:",
        "cpl_try_copy_start:",
        "cmp r8, 8",
        "jb 2f",
        "1:",
        "mov r9, qword ptr [rdx]",
        "mov qword ptr [rcx], r9",
        "add rdx, 8",
        "add rcx, 8",
        "sub r8, 8",
        "cmp r8, 8",
        "jae 1b",
        "2:",
        "cmp r8, 4",
        "jb 3f",
        "mov r9d, dword ptr [rdx]",
        "mov dword ptr [rcx], r9d",
        "add rdx, 4",
        "add rcx, 4",
        "sub r8, 4",
        "3:",
        "cmp r8, 2",
        "jb 4f",
        "mov r9w, word ptr [rdx]",
        "mov word ptr [rcx], r9w",
        "add rdx, 2",
        "add rcx, 2",
        "sub r8, 2",
        "4:",
        "test r8, r8",
        "jz 5f",
        "mov r9b, byte ptr [rdx]",
        "mov byte ptr [rcx], r9b",
        "5:",
        "cpl_try_copy_end:",
        "mov eax, 1",
        "ret",
        "cpl_try_copy_fault:",
        "xor eax, eax",
        "ret",
    );

    extern "C" {
        fn cpl_try_copy_bytes(dst: *mut u8, src: *const u8, len: usize) -> u8;
        static cpl_try_copy_start: u8;
        static cpl_try_copy_end: u8;
        static cpl_try_copy_fault: u8;
    }

    unsafe extern "system" fn copy_veh_handler(info: *mut c_void) -> i32 {
        if info.is_null() {
            return EXCEPTION_CONTINUE_SEARCH;
        }
        let rec = *(info as *const *const u32);
        let ctx = *((info as *const *mut u8).add(1));
        if rec.is_null() || ctx.is_null() {
            return EXCEPTION_CONTINUE_SEARCH;
        }
        let code = *rec;
        if code != EXCEPTION_ACCESS_VIOLATION && code != EXCEPTION_IN_PAGE_ERROR {
            return EXCEPTION_CONTINUE_SEARCH;
        }
        let rip_ptr = ctx.add(CONTEXT_RIP_OFFSET) as *mut u64;
        let rip = core::ptr::read_unaligned(rip_ptr) as usize;
        let start = core::ptr::addr_of!(cpl_try_copy_start) as usize;
        let end = core::ptr::addr_of!(cpl_try_copy_end) as usize;
        if rip < start || rip >= end {
            return EXCEPTION_CONTINUE_SEARCH;
        }
        FAULT_COUNT.fetch_add(1, Ordering::Relaxed);
        let fault = core::ptr::addr_of!(cpl_try_copy_fault) as usize;
        core::ptr::write_unaligned(rip_ptr, fault as u64);
        EXCEPTION_CONTINUE_EXECUTION
    }

    pub fn install() -> bool {
        if VEH_HANDLE.load(Ordering::Acquire) != 0 {
            return true;
        }
        let Some(p) = (unsafe { win32::resolve_proc("kernel32.dll", "AddVectoredExceptionHandler") }) else {
            return false;
        };
        let add_veh: FnAddVeh = unsafe { core::mem::transmute(p) };
        let h = unsafe { add_veh(1, copy_veh_handler as *const () as usize) };
        if h == 0 {
            return false;
        }
        if VEH_HANDLE.compare_exchange(0, h, Ordering::AcqRel, Ordering::Acquire).is_err() {
            if let Some(rp) = unsafe { win32::resolve_proc("kernel32.dll", "RemoveVectoredExceptionHandler") } {
                let rem: FnRemoveVeh = unsafe { core::mem::transmute(rp) };
                unsafe { rem(h) };
            }
        }
        true
    }

    pub fn uninstall() {
        let h = VEH_HANDLE.swap(0, Ordering::AcqRel);
        if h != 0 {
            if let Some(rp) = unsafe { win32::resolve_proc("kernel32.dll", "RemoveVectoredExceptionHandler") } {
                let rem: FnRemoveVeh = unsafe { core::mem::transmute(rp) };
                unsafe { rem(h) };
            }
        }
    }

    #[inline]
    pub unsafe fn try_read_bytes(addr: usize, dst: &mut [u8]) -> bool {
        if !valid_range(addr, dst.len()) {
            return false;
        }
        if dst.is_empty() {
            return true;
        }
        if VEH_HANDLE.load(Ordering::Acquire) != 0 {
            return cpl_try_copy_bytes(dst.as_mut_ptr(), addr as *const u8, dst.len()) != 0;
        }
        // Fallback before VEH install (never hit in normal runtime).
        if let Some(r) = viper_rt::sys::query(addr) {
            if r.readable()
                && r.base.checked_add(r.size).is_some_and(|e| addr + dst.len() <= e)
            {
                core::ptr::copy_nonoverlapping(addr as *const u8, dst.as_mut_ptr(), dst.len());
                return true;
            }
        }
        false
    }
}

#[cfg(not(all(target_os = "windows", target_arch = "x86_64")))]
mod win64 {
    use super::*;

    pub fn install() -> bool {
        false
    }

    pub fn uninstall() {}

    #[inline]
    pub unsafe fn try_read_bytes(addr: usize, dst: &mut [u8]) -> bool {
        if !valid_range(addr, dst.len()) {
            return false;
        }
        if !dst.is_empty() {
            core::ptr::copy_nonoverlapping(addr as *const u8, dst.as_mut_ptr(), dst.len());
        }
        true
    }
}

pub fn install() -> bool {
    win64::install()
}

pub fn uninstall() {
    win64::uninstall();
}

#[inline]
pub fn try_read_bytes(addr: usize, dst: &mut [u8]) -> bool {
    unsafe { win64::try_read_bytes(addr, dst) }
}

#[inline]
pub fn try_read<T: Copy>(addr: usize) -> Option<T> {
    let mut val = core::mem::MaybeUninit::<T>::uninit();
    let dst = unsafe {
        core::slice::from_raw_parts_mut(val.as_mut_ptr() as *mut u8, core::mem::size_of::<T>())
    };
    if try_read_bytes(addr, dst) {
        Some(unsafe { val.assume_init() })
    } else {
        None
    }
}

#[allow(dead_code)]
pub fn faults() -> u64 {
    FAULT_COUNT.load(Ordering::Relaxed)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn valid_range_rejects_null_low_and_overflow() {
        assert!(!valid_range(0, 8));
        assert!(!valid_range(0xFFFF, 4));
        assert!(!valid_range(usize::MAX - 2, 8));
        // Without the guard nothing is read at all.
        assert!(install());
        let x: u64 = 0x1122_3344_5566_7788;
        let ptr = &x as *const u64 as usize;
        assert_eq!(try_read::<u64>(ptr), Some(x));
    }
}
