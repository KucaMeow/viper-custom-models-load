# Custom packs loader

**Own clothes, hair and body parts as real items of the game.** A mod for the [VIper](https://viper-mods.com/) launcher.

The loader has the game load your packs as it loads its own files. The items are then in the game's catalogue: saves keep
them, cloth and fur move, and water, blood and dirt show on them. The loader dresses nobody. **Appearance Menu** asks it
what is there and lists the items on its page *Custom models*.

| In this repository | |
|---|---|
| [src](src) | the loader |
| [pack_slots](pack_slots) | `viper_pack_slots.dll`, a small helper for VODKA: room for more packs with cloth or fur |
| [blender](blender), [tools](tools) | the Blender add-on that makes packs, and the packer it uses |
| [docs/API.md](docs/API.md) | how another mod asks the loader |

## Install

1. Put `viper_custom_packs_loader.dll` where your other VIper mods are.
2. Put packs in `mods/viper_custom_packs_loader/packs` in the game's folder. A pack is two files with one name, `.rpf` and
   `.ttpf`. Don't rename them: the name is a part of the pack.
3. Start the game. The items are in Appearance Menu, under *Custom models*.

To remove a pack, take its two files away. A save with one of its items still loads; the item is just not there.

## Room for packs

The game has room for 3 packs with cloth or fur besides its own, however many items are in them. If yours don't fit, a window
opens and offers two ways:

- **More room.** Needs `viper_pack_slots.dll` in the `mods` folder beside `vodka.exe`; works with VODKA only.
- **Merge packs into one.** Works everywhere. The old files are kept in `packs/merged_from`.

The window also opens with the mod's menu key and from Appearance Menu.

## Settings

`mods/viper_custom_packs_loader.toml`, section `[mod]`:

| Setting | |
|---|---|
| `load_packs = false` | loads no packs, to find out if one of them is at fault |
| `language = "de"` | another language than the game's |

## Making packs

Install the add-on's `.zip` in Blender (Edit > Preferences > Add-ons > Install). It has a guide of its own, in Russian for now.

**It can't make packs yet on another computer.** The *Own items* panel needs data made from the game, which can't be shared, and
the part that makes it from your own copy isn't finished: see [tools/README.md](tools/README.md#data). Changing the game's own
models (the *Change a piece of the game* panel) works; it needs [SixNG](https://github.com/holdmysocks/SixNG).

## Build

    cargo build --release --locked
    cargo test --lib --locked
    python tools/build_addon.py --public

`tools/cjk_glyphs.py` makes the letters for Korean, Japanese and Chinese anew when `src/lang` changes.

## Licences

GPL-3.0-or-later, see [LICENSE](LICENSE). Parts of others: [licenses](licenses).
This is a fan project; it is not made or supported by the makers of the game, and holds none of its files.
