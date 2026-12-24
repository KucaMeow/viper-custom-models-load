# Custom packs loader

<img src="docs/thumbnail.png" alt="Custom packs loader" width="720">

**Your own clothes, hair and accessories as real items of the game.** A mod for the [VIper](https://viper-mods.com/) launcher,
with a Blender add-on for making the items.

![The Blender add-on with a Santa hat made in it](docs/addon.jpg)

**Contents:** [What it does](#what-it-does) · [What you need](#what-you-need) · [Install the mod](#install-the-mod) · [Install packs](#install-packs) ·
[Room for packs](#room-for-packs) · [Blender add-on](#the-blender-add-on) · [Tutorial](#tutorial) · [If something is wrong](#if-something-is-wrong) ·
[How it works](#how-it-works) · [For developers](#for-developers)

## What it does

- Loads **packs**: archives with models, textures and wardrobe entries of your own.
- Adds the items next to the game's own. Nothing is replaced, and none of the game's files are changed.
- Items behave like the game's: cloth and fur move, and water, blood and dirt show on them, if the pack's author set that up.
- Saves remember what you wear. If you take a pack away, a save with one of its items still loads, just without the item.
- Tells you when a pack doesn't fit, and helps you make room or merge packs.
- Speaks all 13 languages of the game and follows the game's language.

The loader dresses nobody by itself. **Appearance Menu** asks it what is there and lists the items on its page **Custom models**.

## What you need

| | |
|---|---|
| [VIper](https://viper-mods.com/) | starts the game with mods |
| **Custom packs loader** | this mod |
| **Appearance Menu** | puts the items on. It must be a version that works with this loader: **2.0.2 and older don't**, the first one that does is still to be released |
| Packs | your own, or from other people |
| `viper_pack_slots.dll` | optional, VODKA only: [room](#room-for-packs) for more packs with cloth or fur |

## Install the mod

1. Download `viper_custom_packs_loader.dll` and `viper_custom_packs_loader.ui.html` from
   [Releases](https://github.com/KucaMeow/viper-custom-models-load/releases).
2. Put both where your other VIper mods are. The second is the mod's page in the launcher.
3. Start the game once. The mod makes the folder `mods/viper_custom_packs_loader/packs` in the game's folder.

## Install packs

A pack is **two files with the same name**: `name.rpf` (models and items) and `name.ttpf` (textures).

1. If the pack came as a `.zip`, unpack it.
2. Put both files in the game's folder, in `mods/viper_custom_packs_loader/packs`:

   ```text
   <game folder>/
     mods/
       viper_custom_packs_loader/
         packs/
           santa_hat.rpf
           santa_hat.ttpf
   ```

3. Start the game again. Packs are loaded only at its start.
4. Open Appearance Menu > **Custom models** and choose an item.

**Don't rename the files**: the name is a part of the pack. Each item is made for one character's build: a hat made
for Jason won't sit right on Lucia. A pack can hold an item for each of them.

To remove a pack, close the game and take both files away.

## Room for packs

The game has room for **3** packs with cloth or fur besides its own, no matter how many items are in each. Packs without cloth and fur don't
count. If yours don't fit, a window opens and offers two ways:

- **More room.** Put `viper_pack_slots.dll` in the `mods` folder beside `vodka.exe`, choose the number in the window and restart the game.
  Works with VODKA only and takes some memory.
- **Merge packs into one.** Works everywhere. The merged pack is made at the next start; the old files are kept in `packs/merged_from`.
  Items stay the same, so saves keep them.

The window also opens with the mod's own menu key and from Appearance Menu (Custom models > Room for packs).

## Settings

On the mod's page in the launcher (**Installed mods**), which also shows your packs, what is in them, and whether your Appearance Menu
works with them. Or by hand in `mods/viper_custom_packs_loader.toml`, section `[mod]`:

| Setting | |
|---|---|
| `load_packs = false` | loads no packs, to find out if one of them is at fault |
| `language = "de"` | another language than the game's |

## The Blender add-on

The add-on makes models ready for the game. It has a tab of its own in the sidebar of the 3D view, with these panels:

| Panel | What it is for |
|---|---|
| **Game and SixNG** | where your game and SixNG are, a button that checks both, and one that makes the data *Own items* needs |
| **Own items** | the whole way from a model to a pack: choose who wears it, fit the model, hide the body under it, set up cloth, dirt and fur, write the pack |
| **Garment of the game** | takes a garment of the game as a start, or gives its movement and folds to your model |
| **Movement** | plays walking, running and other movements, to look for holes before you start the game |
| **Change a piece of the game** | the older way: Appearance Menu shows your model in place of an existing piece (its `custom_models` folder) |

### Install the add-on

1. You need **Blender 4.1** and [SixNG](https://github.com/holdmysocks/SixNG), a separate program that takes models out of your own copy
   of the game. Its page says how to get it.
2. Download `blender_addon.zip` from [Releases](https://github.com/KucaMeow/viper-custom-models-load/releases). Don't unpack it.
3. In Blender: **Edit > Preferences > Add-ons > Install…**, choose the zip and tick **Appearance Menu Tools**.
4. Point at the 3D view, press **N** and open the tab **Appearance Menu**.
5. In the panel **Game and SixNG** set:
   - **sixng.exe**: the program, or the folder it is in;
   - **Game folder**: the folder with `packs.rpf` and the game's other `.rpf` files;
   - **Models folder**: where models from the game are put. Can stay empty.
6. Press **Check**. It should say "Works: SixNG sees … archives".
7. Press **Make the data**. *Own items* needs it: tables of the game's kinds of clothes, of their movement and of what they hide, made from your own copy
   of the game. It is needed once and takes about 5 minutes; Blender stays free meanwhile. If you stop it, it goes on from there the next time.
   The tables stay on your computer, in the models folder: they come from the game, so don't share them.

### In short: a new item

This is the *Own items* panel from top to bottom.

1. Load who will wear it: **Jason**, **Lucia** or another character.
2. Import your model, or start from a garment of the game.
3. Choose its **Kind**, press **Join seams** and **Put in place**, and finish the fit by hand.
4. Clothes that bend: **Take movement from the body**, or **Take its movement** from a similar garment.
5. **Hide as this kind does** hides the body under the item.
6. If you like, set up cloth, dirt and fur.
7. Check it in the panel **Movement**, then press **Stop**.
8. **New pack**, fill in **Name**, **Add to the pack**. Then [install the pack](#install-packs).

An item has one material and at most 65,535 vertices. Before you share a pack, check the licence of the model and name its author.

## Tutorial

The illustrated guide explains every button of the add-on, with a quick start and a list of common problems (PDF, 9 pages):

[English](https://github.com/KucaMeow/viper-custom-models-load/releases/latest/download/Blender-addon-guide-en.pdf) ·
[Deutsch](https://github.com/KucaMeow/viper-custom-models-load/releases/latest/download/Blender-addon-guide-de.pdf) ·
[Español](https://github.com/KucaMeow/viper-custom-models-load/releases/latest/download/Blender-addon-guide-es.pdf) ·
[Español (México)](https://github.com/KucaMeow/viper-custom-models-load/releases/latest/download/Blender-addon-guide-es-mx.pdf) ·
[Français](https://github.com/KucaMeow/viper-custom-models-load/releases/latest/download/Blender-addon-guide-fr.pdf) ·
[Italiano](https://github.com/KucaMeow/viper-custom-models-load/releases/latest/download/Blender-addon-guide-it.pdf) ·
[Polski](https://github.com/KucaMeow/viper-custom-models-load/releases/latest/download/Blender-addon-guide-pl.pdf) ·
[Português (Brasil)](https://github.com/KucaMeow/viper-custom-models-load/releases/latest/download/Blender-addon-guide-pt-br.pdf) ·
[Русский](https://github.com/KucaMeow/viper-custom-models-load/releases/latest/download/Blender-addon-guide-ru.pdf) ·
[日本語](https://github.com/KucaMeow/viper-custom-models-load/releases/latest/download/Blender-addon-guide-ja.pdf) ·
[한국어](https://github.com/KucaMeow/viper-custom-models-load/releases/latest/download/Blender-addon-guide-ko.pdf) ·
[简体中文](https://github.com/KucaMeow/viper-custom-models-load/releases/latest/download/Blender-addon-guide-zh-hans.pdf) ·
[繁體中文](https://github.com/KucaMeow/viper-custom-models-load/releases/latest/download/Blender-addon-guide-zh-hant.pdf)

## If something is wrong

| | |
|---|---|
| Appearance Menu says **Needs Custom packs loader** | The loader isn't running. Check that its `.dll` is with your other mods, then restart the game |
| There is no such page, or it knows nothing of packs | Your Appearance Menu is too old, see [What you need](#what-you-need) |
| A pack isn't listed | Both files must be in `packs`, with the names they came with. Restart the game |
| A pack is **not loaded** | Open Room for packs: it says why. Make room or merge packs |
| The game doesn't start with a pack | Set `load_packs = false`, or take packs out one by one, to find the one at fault |
| An item is gone from a save | Its pack isn't loaded. Put the pack back |
| The add-on says **Needs game data** | Press Make the data in the panel Game and SixNG |
| **Another version of the game?** while making the data | The add-on knows where things are in one version of the game, and yours is a different one |
| The add-on says **sixng.exe isn't there** or **No packs.rpf in the game folder** | Correct the path in the panel Game and SixNG |

Something else? Open an [issue](https://github.com/KucaMeow/viper-custom-models-load/issues) and add `viper_custom_packs_loader.log` from the game's `mods` folder.
Look through it first: it can hold the path of your game.

## How it works

Right after the game has loaded its own content, and before it reads a save, the loader has the game load your packs with the same functions.
From then on the items are in the game's own catalogue, and the game itself takes care of their models, textures and movement.

Packs can't be signed as the game's archives are, so the signature check lets them through while they are being opened; it stays as it is for
everything else. This happens in memory only: no file of the game is changed. The helper `viper_pack_slots.dll` changes one number in memory at
the game's start, the room for packs.

The addresses belong to one version of the game. The loader checks the code it is about to hook and leaves it alone if it isn't what it knows, so after an
update of the game packs may stop loading until the mod is updated.

## For developers

| In this repository | |
|---|---|
| [src](src) | the loader |
| [docs/API.md](docs/API.md) | how another mod asks it for packs and items |
| [pack_slots](pack_slots) | the helper for more room |
| [blender](blender) | the Blender add-on |
| [tools](tools) | the packer the add-on uses; it also works from the command line |

```sh
cargo build --release --locked
cargo test --lib --locked
python tools/build_addon.py --public
```

`tools/cjk_glyphs.py` makes the letters for Korean, Japanese and Chinese anew when `src/lang` changes.

## Licences

GPL-3.0-or-later, see [LICENSE](LICENSE). Parts of others: [licenses](licenses).
This is a fan project; it is not made or supported by the makers of the game.
