# plan_blircles.md — UI unification: blircle buttons & fields

**Status:** plan (v1, 2026-12-21). One stage per commit; battery + CI green per
stage; version lockstep trio (buildozer.spec + sHades.SERVER_VERSION +
kivy_client.APP_VERSION) bumped when landing.

> **Receipt — stage 1 (v0.36.85):** DONE. FancyMDButton now enforces the
> blircle contract (`radius = min(w, h)/2`, bound to size) and gained
> `fill_rgba` / `background_color`-proxy fills that survive the state
> machine. All 38 plain Buttons migrated to house buttons: kivy_client ×13,
> app_menus ×16, app_governance ×6, ui_user_settings `_btn`, ui_applet_approval
> ×3, context-menu rows; the composer attach button's kv canvas went pill
> (`self.height / 2`). New battery `tests/test_uix_blircles.py` (25 checks).
> Local: polish_e 60/0, overflow 30/0 both geometries, ui_layout 38/0,
> icons 18/0, sitenav clean, flake8 clean. test_uix_field_borders has 5
> pre-existing failures identical on clean origin/main (environmental; CI
> arbitrates).

**Blircle (definition):** a box whose corner radius is half its height — a
pill; a perfect circle when square. Target state: **every button and every
text field in the client renders as a blircle.** Decorative surfaces
(message bubbles, cards, badges) are NOT forced to pills; they get their own
consistent radius scale (stage 3).

---

## 1. Current state (grounded in source)

### Buttons

| Surface | Count | Shape today | Evidence |
|---|---|---|---|
| `FancyMDButton` (KivyMD 2.0.0 `MDButton` subclass) | ~54 build sites (app_attachments.py, ui_server_config.py, client_widgets.py, kivy_client.py) | **Already pill by accident**: `BaseButton.radius` defaults to `[dp(20),]` (kivymd/uix/button/button.py:939) and nothing in the repo overrides it — but only because the default happens to be 20dp. No explicit contract; any KivyMD upgrade or per-widget `radius` set breaks it silently. | client_widgets.py:505; button.py:939 |
| Plain Kivy `Button` | **38 sites** | Square grey rectangles, some with `background_normal=""`, ad-hoc fills. No hover, no press dip, no disabled dim — none of the Fancy state language. | app_governance.py ×6, app_menus.py ×14, kivy_client.py ×12, ui_applet_approval.py:63, ui_user_settings.py:48, client_widgets.py:832 (context menu) |
| `MDIconButton` | kivy_client.py | Circular natively (kv rule `radius: [self.height / 2,]`). | button.kv:207 |

DESIGN.md §Buttons says "one widget carries every action button" — the 38
plain Buttons violate the project's own one-button-language rule.

### Fields

- All fields are `MDTextField` (`mode="filled"`): ~20 sites in kv_md.kv +
  helpers (`ui_server_config._field`, kivy_client.py).
- `MDTextField.radius` exists (`VariableListProperty([dp(4)]*4)`,
  textfield.py:1268) **but the filled-mode fill rect hard-codes top-only
  rounding**: `radius: self.radius[0], self.radius[1], 0, 0`
  (kivymd/uix/textfield/textfield.kv:40). **A filled field can never render
  a full blircle via the radius property.** Patching site-packages is not an
  option; a wrapper is the only clean route.
- The composer field (kv_md.kv:840) already sets `radius: [dp(14)]*4` +
  G5 border tokens — and still renders top-only rounding.
- `tests/test_uix_field_borders.py` pins `line_color_normal` = border_subtle
  and `line_color_focus` = border with `theme_line_color == "Custom"`. The
  redesign must keep those token semantics or update the battery knowingly.

### Decorative radii (kv_md.kv canvas, inconsistent scale)

`dp(8)` (channel ctrl), `dp(10)` ×3 (selection, badge, site nav),
`dp(12)` ×2 (bubbles), `dp(14)` ×2 (composer attach btn + field),
`dp(24)` ×2 (primary badge, panel). DESIGN.md defines sm 4 / md 8 / lg 12 /
pill 16 — the implementation matches none of them exactly.

---

## 2. Design decision

1. **One radius rule for interactives:** buttons and fields draw their fill
   with `radius = height / 2`, computed at draw time (not a fixed dp) so
   30px and 44px controls are equally perfect pills. Square widgets become
   circles automatically.
2. **Fields taller than 56dp (multiline composer) get `dp(16)` fixed** — a
   full pill on a five-line stadium reads wrong. Codified in DESIGN.md.
3. **Buttons taller than 56dp:** same rule applies (still height/2 — a
   stadium is the correct pill form for elongated buttons).
4. **Token surface:** add `rounded.blircle: 50%` (documented as
   "height/2 at draw time") to DESIGN.md's `rounded:` map; buttons move from
   `{rounded.md}` to `{rounded.blircle}`, `input-field` likewise. Field focus
   keeps the `border` token; normal keeps `border-subtle` (G5 semantics
   preserved — the field-borders battery keeps validating real values).
5. **No third-party surface changes:** the KivyMD constraint above is
   answered with our own wrapper, not a fork of KivyMD.

---

## 3. Stages

### Stage 1 — Buttons: make the blircle a contract, not a coincidence

- `FancyMDButton.__init__`: set `self.radius = [dp(20), ]` explicitly AND
  `self.bind(size=...)` to re-derive `[self.height / 2]` — pill at any
  height, immune to KivyMD default changes. (Kivy `RoundedRectangle` clamps
  radius > height/2; we still set the exact value for the battery to assert.)
- Migrate the **38 plain Buttons** to the house widgets, per file, smallest
  first:
  1. `ui_user_settings.py:48`, `ui_applet_approval.py:63` (helpers — one
     change upgrades every caller),
  2. `app_menus.py` (14 popups),
  3. `app_governance.py` (6 panel buttons),
  4. `kivy_client.py` (12 dialogs),
  5. `client_widgets.ContextMenuOverlay` (menu stays a rounded container
     `dp(12)`; its rows stay rows — menus are not buttons).
- Preserve every existing binding (`on_press`/`on_release`), `disabled`
  logic and geometry constraints; migrated buttons gain hover/press/
  disabled states for free — that IS the beautify step for them.
- Sweep `tests/` for button censuses and geometry pins BEFORE pushing (the
  known stale-pin class); update deliberately, never by weakening.

### Stage 2 — Fields: `BlircleField` wrapper

- New widget (client_widgets.py): a `FloatLayout` that draws, on
  `canvas.before`, the pill fill (`input_bg` / `input_bg_focus` when focused)
  and the G5 border line (`border_subtle` normal / `border` focused) with
  `radius = height/2` (or `dp(16)` when height > 56dp), containing an
  `MDTextField` with transparent fill and no native line.
- Keep `MDTextFieldHintText`, `helper_text` (the composer's attach progress
  rides the persistent helper — kv_md.kv:866), `multiline` + `min_height` /
  `max_height` growth, cursor color, and all `.text` reads/writes working —
  the MDTextField stays inside, so existing code paths keep functioning.
- Convert sites in two waves: helper-built fields (`ui_server_config._field`)
  first, then the ~20 kv_md.kv sites (composer last — it is the most
  constrained).
- Update `test_uix_field_borders.py` to assert the WRAPPER draws the token
  border (same theme keys, new draw site) — a strengthening, not a weaken.
- New `tests/test_uix_blircles.py`: walks the built app under xvfb at BOTH
  geometries (the test_uix_layout_overflow pattern) and asserts
  - every `FancyMDButton`/`MDButton` in every screen has `radius == height/2`
    (± 1px),
  - every field container draws a full-radius fill (wrapper property),
  - tall fields use the dp(16) rule.

### Stage 3 — Decorative radii: one scale, zero magic numbers

- Map the 10 kv_md.kv canvas radii onto a documented scale: bubbles `dp(12)`
  (unchanged), controls/rows → pill (they are tappable), badges keep pill
  (already height/2 effectively), large panels/cards `dp(24)` codified as
  `rounded.xl`.
- Replace the literals with app-level properties (`app.radius_bubble`,
  `app.radius_ctrl`, `app.radius_xl`) so a future restyle is a one-line
  change and themes cannot desync.

### Stage 4 — Visual QA pass

- Run the real client under xvfb; screenshot connect, chat, composer,
  config, governance, menus, voice/video panels; verify pill geometry,
  focus rings, disabled states, narrow-geometry overflow
  (`xvfb-run -s "-screen 0 400x500"` + 342×384 per the established recipe).
- Update DESIGN.md (tokens, Buttons §, new BlircleField section) and this
  plan's receipt column.

---

## 4. Verification per stage

| Gate | Command / note |
|---|---|
| New battery | `xvfb-run -a /usr/bin/python tests/test_uix_blircles.py` |
| Field borders | `xvfb-run -a /usr/bin/python tests/test_uix_field_borders.py` |
| Overflow | `xvfb-run -a /usr/bin/python tests/test_uix_layout_overflow.py` (FULL file, both geometries) |
| Geometry/icons | test_ui_layout.py, test_icons_geom.py, test_sitenav_g_navchrome.py |
| Lint | flake8, max-line 100, repo extend-ignores; no backslash continuations |
| CI | tests.yml AND build.yml (3.10 compat — no `hashlib.file_digest` etc.); watch build.yml backgrounded from the first call |

---

## 5. Risks

- **KivyMD filled-field top-only rounding** (textfield.kv:40) — wrapper is
  mandatory; do not chase the `radius` property.
- **Stale test pins** on button/field geometry (historical pattern in this
  repo) — sweep per stage, before CI.
- **Composer multiline pill** — mitigated by the ≤56dp rule; verify at
  max_height 144dp.
- **SimpleNamespace stub batteries** bind mixin methods — new kwargs in
  shared builders (e.g. `_btn`, `_field`) must stay optional/getattr-guarded.
- **Themes:** every new fill/border reads `theme_colors` keys only; Daylight
  and all presets must render correctly (no literal hexes in the wrapper).
