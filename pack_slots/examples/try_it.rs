//! Loads the helper, then the game's prepared image as VODKA does, but so that none of the game runs, and shows
//! the bytes at the place: `try_it <helper.dll> <larp-image-....dll> <the game's .exe>`.
use std::os::windows::ffi::OsStrExt;
#[link(name = "kernel32")]
extern "system" {
    fn LoadLibraryExW(name: *const u16, file: *const u8, flags: u32) -> *const u8;
}
fn load(path: &std::ffi::OsStr, flags: u32) -> *const u8 {
    let wide: Vec<u16> = path.encode_wide().chain([0]).collect();
    // SAFETY: a zero-terminated path.
    unsafe { LoadLibraryExW(wide.as_ptr(), std::ptr::null(), flags) }
}
fn main() {
    let a: Vec<_> = std::env::args_os().collect();
    println!("helper {:?}", load(&a[1], 0));
    // As VODKA does it: the prepared image has no entry point and no imports.
    const RUN_NOTHING: u32 = 0;
    let game = load(&a[2], RUN_NOTHING);
    println!("game {game:?}");
    if !game.is_null() {
        // SAFETY: inside the mapped image.
        println!("{:02x?}", unsafe { game.add(0x05A7_9937).cast::<[u8; 5]>().read() });
    }
}
