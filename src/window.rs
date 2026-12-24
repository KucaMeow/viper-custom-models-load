//! A window in the middle of the screen: rows to choose from, and a text under them.
//!
//! It is drawn by a copy of VIper's menu movie (`window.gfx`), moved to the middle.
//!
//! The movie is loaded once and then only hidden: unloading it can hang the game.

use alloc::format;
use alloc::rc::Rc;
use alloc::string::String;
use core::cell::RefCell;

use viper::{Game, Movie, MovieArg, Result};

use crate::lang;

static MOVIE: &[u8] = include_bytes!("window.gfx");
/// The menu's place and width.
const MENU_X: f64 = 72.0;
const MENU_W: f64 = 675.0;

/// The size of the game's UI, in the pixels of its movies.
fn size() -> (f64, f64) {
    // SAFETY: only called from timers and menu events, which run on the home thread in the hook.
    let (w, h) = unsafe { viper_rt::ui::ui_size() }.unwrap_or((1920.0, 1080.0));
    (f64::from(w), f64::from(h))
}

/// How far the menu is moved to be in the middle.
fn moved() -> (f64, f64) {
    let (w, h) = size();
    ((w - MENU_W) / 2.0 - MENU_X, h * 0.12)
}

#[derive(Default)]
struct Window {
    movie: Option<Movie>,
    /// The language the movie was loaded for.
    lang: usize,
    /// Moved to the middle already.
    placed: bool,
}

impl Window {
    /// Loads the movie, or loads it again if the language is another one now: that has other letters.
    fn load(&mut self, g: &Game<'_>) -> Result<()> {
        if self.lang != lang::now() {
            // The old one is only hidden: unloading it can hang the game.
            if let Some(mut m) = self.movie.take() {
                m.hide(g);
                core::mem::forget(m);
                self.placed = false;
            }
        }
        if self.movie.is_none() {
            self.lang = lang::now();
            self.movie = Some(g.load_movie(lang::movie(MOVIE))?);
        }
        Ok(())
    }
}

/// The text under the rows: 426 pixels wide, letters of 17.
fn below_rows(text: &str) -> String {
    lang::lines(lang::tr(text), 426.0 / 17.0)
}

/// The window; its movie is loaded when it is first shown.
#[derive(Clone, Default)]
pub struct Shared(Rc<RefCell<Window>>);

impl Shared {
    /// Shows rows as the menu's movie takes them, one of them highlighted, and a text under them. False
    /// while the movie isn't ready: call it again.
    pub fn rows(&self, g: &Game<'_>, title: &str, rows: &str, highlighted: i32, below: &str) -> bool {
        let Ok(mut w) = self.0.try_borrow_mut() else { return false };
        let w = &mut *w;
        if let Err(e) = w.load(g) {
            viper::log!("window: {e}");
            return false;
        }
        let Some(m) = w.movie.as_mut() else { return false };
        if !m.ready(g) {
            return false;
        }
        if !w.placed {
            let (x, y) = (number(g, m, "root.x") + moved().0, number(g, m, "root.y") + moved().1);
            let _ = m.set(g, "root.x", MovieArg::Num(x));
            let _ = m.set(g, "root.y", MovieArg::Num(y));
            w.placed = true;
        }
        let args = [
            MovieArg::Str(&lang::tr(title)),
            MovieArg::Null,
            MovieArg::Str(""),
            MovieArg::Str(rows),
            MovieArg::Int(highlighted),
            MovieArg::Str(&below_rows(below)),
        ];
        match m.call(g, "root.viper_set", &args).and_then(|_| m.show(g)) {
            Ok(()) => true,
            Err(e) => {
                viper::log!("window: {e}");
                false
            }
        }
    }

    pub fn hide(&self, g: &Game<'_>) {
        let Ok(mut w) = self.0.try_borrow_mut() else { return };
        if let Some(m) = w.movie.as_mut() {
            let _ = m.call(g, "root.viper_hide", &[]);
            m.hide(g);
        }
    }
}

/// One row as the menu's movie takes it, in the game's language.
pub fn row(label: &str, detail: &str) -> String {
    format!("a\t{}\t{}", lang::tr(label), lang::tr(detail))
}

fn number(g: &Game<'_>, m: &Movie, path: &str) -> f64 {
    match m.get(g, path) {
        Ok(viper::MovieValue::Num(n)) => n,
        Ok(viper::MovieValue::Int(n)) => n.into(),
        _ => 0.0,
    }
}
