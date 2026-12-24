# viper_pack_slots

The game has room for the cloth maps of 3 packs with cloth or fur besides its own. The room is measured once, before
any mod of the menu's sort is loaded. This small library is loaded before the game and makes the room as big as the
player chose in the Custom packs loader.

- Install: put `viper_pack_slots.dll` in the `mods` folder beside `vodka.exe`. Remove the file to undo it.
- It works with VODKA/LARP only. With anything else, merge packs instead.
- It changes five bytes of the game in memory, and only if they are the ones it knows.

Build it outside the mod's folder, whose linker settings are not for it:

    cd /
    cargo build --release --manifest-path <repo>/pack_slots/Cargo.toml
