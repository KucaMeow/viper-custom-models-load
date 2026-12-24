//! The game's mounted texture pools: whether a texture is in one, and how many there are.
//!
//! The table is emptied and filled again when a session ends and another begins: only its number of pools
//! says which entries are real, the rest are left over from before. So every read here is a checked one.

use viper_rt::link::game_addr;

use crate::safe_mem::try_read as get;

/// Pointers to the pools, and how many of them there are.
const PAGES: u32 = 0x0929_CF20;
const POOLS: u32 = 0x0929_CF18;
const REBUILD: u32 = 0x01DA_5270;
const MOST: usize = 256;
/// The game stops itself (int3 at 0x3BDD6E8) when it mounts one more pool than this.
const FULL: u32 = 255;
/// Pools that stay free, for what the game may still mount.
const FREE: u32 = 4;

/// Mounted pools, and how many there may be before ours have to stop. Each pack has one.
pub fn room() -> Option<(u32, u32)> {
    Some((get::<u32>(game_addr(POOLS))?, FULL - FREE))
}

/// Whether one of the mounted pools has a texture of this key.
pub fn has(key: u64) -> bool {
    descriptor(key).is_some()
}

/// The descriptor of a mounted texture. A pool's keys are sorted and parallel to its descriptors.
fn descriptor(key: u64) -> Option<usize> {
    let pools = (get::<u32>(game_addr(POOLS))? as usize).min(MOST);
    // Those of our packs are the last ones.
    (0..pools).rev().find_map(|i| {
        let pool = get::<usize>(game_addr(PAGES) + i * 8).filter(|&p| p != 0)?;
        let keys = get::<usize>(pool + 0x10).filter(|&k| k != 0)?;
        let (mut lo, mut hi) = (0, get::<u32>(pool + 0x20)? as usize);
        while lo < hi {
            let mid = (lo + hi) / 2;
            match get::<u64>(keys + mid * 8)?.cmp(&key) {
                // The descriptors are at the start of the pool's record, 8 bytes each.
                core::cmp::Ordering::Equal => return Some(get::<usize>(pool)? + mid * 8),
                core::cmp::Ordering::Less => lo = mid + 1,
                core::cmp::Ordering::Greater => hi = mid,
            }
        }
        None
    })
}

/// Has the game rebuild its index from texture names to pools, as it does after its own packs.
pub fn rebuild_index() {
    // SAFETY: the game's own function: no arguments, takes the database lock itself.
    unsafe {
        let f: extern "system" fn() = core::mem::transmute(game_addr(REBUILD));
        f();
    }
}
