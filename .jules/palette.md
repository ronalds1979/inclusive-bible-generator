## 2023-10-22 - Disable interactive buttons before state allows

**Learning:** When UI elements like "Copy" buttons are present but there's nothing to copy yet, it's better UX to explicitly disable them rather than leaving them active (which could lead to user confusion or silent failures). In Python Desktop apps (customtkinter), using `state="disabled"` is an easy way to signal this.
**Action:** Next time I design or refine a UI, I will ensure actions that depend on a previous action (like generation) are explicitly disabled until the prerequisite action completes.

## 2024-05-18 - Use Inline Component Feedback for Copy Buttons
**Learning:** While global status labels are good for general app state, interactions like "Copy to Clipboard" feel much more responsive when the button itself provides visual feedback (like prepending a '✓ ' temporarily). This localized feedback confirms to the user exactly which button action succeeded.
**Action:** Next time I design or refine a UI, I will implement inline, temporary visual feedback on the specific UI component that was interacted with, rather than relying solely on global success messages.

## 2024-05-18 - Use Inline Component Feedback for Primary Actions
**Learning:** Adding temporary inline feedback (like a checkmark) directly to the main action buttons ("Generate Content", "Fetch Verse") provides a much more satisfying and reassuring UX compared to only updating a secondary global status label.
**Action:** When implementing primary or long-running actions, apply localized temporary visual feedback on the button itself upon success to confirm completion.
## 2024-05-19 - Semantic Status Colors (Cognitive Accessibility)
**Learning:** Initializing generic status labels with a single color (e.g., green) causes cognitive dissonance when error or neutral messages are displayed. In customtkinter, this can be confusing to users relying on visual cues.
**Action:** When updating a shared `CTkLabel` for status messages, always dynamically configure `text_color` (`green` for success, `red` for error, `gray` for loading/neutral) alongside the text update to maintain semantic consistency.

## 2026-10-30 - Dynamic Button States
**Learning:** In customtkinter, binding real-time state updates to interactive elements (disabling buttons when required inputs are empty) prevents silent action failures and gives immediate visual feedback.
**Action:** Always map empty input states to disabled button states for async actions.
## 2026-10-31 - [Empty State UI Prompt]
**Learning:** Hardcoded empty states (like 'No image generated yet') reduce user clarity and fail internationalization.
**Action:** Always map empty state placeholder text to localized keys in JSON and ensure they dynamically reset when input fields are cleared.
## 2024-11-01 - Missing Live Preview Triggers
**Learning:** In applications with live preview panels, failing to trigger a preview update when a user makes a selection (like choosing a background image from a dropdown) breaks the interaction flow, as the UI state changes but the visual feedback doesn't immediately reflect it.
**Action:** Always ensure that every input or selection change that affects visual output has a bound event to trigger an immediate live preview update.
## 2024-05-25 - Use Hourglass Indicator for Async Action Feedback
**Learning:** During long-running async operations (like fetching a verse or generating content), users may wonder if the application is frozen. Simply disabling the button isn't enough; prepending an hourglass indicator (⏳ ) to the button's text clearly communicates that a process is ongoing and prevents duplicate clicks.
**Action:** When an action button triggers a background thread, immediately disable it and update its text to include "⏳ " to provide clear, localized, and inline loading feedback, ensuring to revert to the original text and state upon success or failure.
## 2026-11-07 - Disable Dependent UI Elements
**Learning:** When a UI interaction depends on a prerequisite state (like a Voice selection dropdown relying on a TTS generation checkbox), failing to disable the dependent element increases cognitive load and invites configuration confusion.
**Action:** Always link the interactive `state` of dependent dropdowns/inputs to the primary checkbox or toggle, preventing interaction until the required feature is enabled.

## 2026-11-10 - Read-only Output Widgets
**Learning:** In customtkinter, output-only widgets like `CTkTextbox` used alongside programmatic 'copy' buttons can cause user confusion if left editable, as the copy buttons ignore direct edits.
**Action:** Always initialize output-only `CTkTextbox` widgets with `state="disabled"`. When programmatic updates are needed, temporarily set `state="normal"`, apply changes, and revert to `state="disabled"` to prevent user edits while ensuring programmatic copying works correctly.

## 2024-11-11 - Prevent Race Conditions During Async Loads
**Learning:** During initial application load, async API fetches can cause UI race conditions if dependent controls are initialized in an active state. For instance, evaluating an input field during live preview might inadvertently enable a button before the required API data is fully loaded.
**Action:** Initialize dependent API controls (like dropdowns and fetch buttons) with `state="disabled"` and explicitly manage a background loading flag (e.g., `api_loading = True`). Only evaluate and enable these controls once the async fetch resolves.


## 2026-11-17 - Non-Destructive Hover Hints, Contrast Guardrail & Immediate Preview
**Learning:** Binding `<Leave>` on icon buttons to unconditionally clear a shared status label wipes out active success or error notifications whenever the user moves the pointer past a button. Additionally, launching with an empty preview pane and no low-contrast warning leaves desktop users guessing until export.
**Action:** Snapshot and conditionally restore the previous status message/color on hover exit, auto-populate the initial verse preview on startup, add a real-time contrast warning banner with a one-click fix, support vertical drag/double-click on the preview canvas, and expose an "Open Folder" button after generation.

## 2026-11-17 - Live Alt-Text/Caption Preview, Quick Clear & Font Reset
**Learning:** Waiting until full image/audio export before populating the Alt-Text and Social Media Caption textbox (and enabling copy buttons) prevents users who only want accessible text or quick copy-paste workflows from seeing immediate feedback. Also, having a reset shortcut for vertical offset without an equivalent reset for font size feels asymmetric.
**Action:** Generate and display Alt-Text and Caption synchronously during debounced live previews (and clear/disable copy buttons when inputs are empty), add a one-click `↺ 60` font-size reset button, surface a live character count with a `✕` clear action above the verse box, and bind `Ctrl+F` / `Ctrl+D` shortcuts.

## 2026-11-20 - Empty-State Parity and Immediate Language Sync for Output Textbox
**Learning:** Leaving `output_textbox` blank when inputs are empty or cleared creates an unexplained empty box next to disabled Copy buttons, and switching UI language left `output_textbox` stale until the next debounced preview.
**Action:** Show a muted localized `output_empty_state` message in `output_textbox` whenever verse or reference is empty, and reset/sync `_sync_live_output_texts` directly inside `update_ui_texts`.

## 2026-11-24 - Live Hex Color Validation & Init-Order Guard in CustomTkinter
**Learning:** `_sync_color_swatch()` is invoked during `__init__` before `status_label` is constructed, so updating status-bar validation from color sync helpers requires guarding `hasattr(self, "status_label")`. Leaving `generate_btn` enabled on invalid custom hex input also allowed silent fallback exports without explaining the `#RGB`/`#RRGGBB` format.
**Action:** Guard `status_label` updates with `hasattr`, surface a localized hex-format error message while invalid (and clear it when valid or switching back to presets), and include `_is_valid_hex_color()` in `generate_btn` readiness checks.

## 2026-11-27 - CTkTextbox Validation Borders & Guarding Silent Text Truncation
**Learning:** Unlike `CTkEntry`, CustomTkinter's `CTkTextbox` defaults to `border_width=0` in the theme, so setting `border_color="red"` alone produces no visible error border when input exceeds the 5,000-character limit. Leaving `generate_btn` enabled above 5,000 characters also silently truncated verses on export.
**Action:** Explicitly toggle `border_width=2` alongside `border_color="red"` on `CTkTextbox` during invalid states (restoring `border_width=0` and the theme border when valid), surface a localized limit error in `status_label`, and disable `generate_btn` while over the character limit.

## 2026-11-30 - CTkButton Clicks Do Not Trigger CTkEntry FocusOut
**Learning:** On desktop Tkinter/CustomTkinter, clicking a `CTkButton` does not steal keyboard focus from a `CTkEntry`, so `<FocusOut>`-only sync bindings on quick-reference chapter/verse fields leave the main reference input stale when the user clicks Fetch right after typing.
**Action:** Sync quick-input `CTkEntry` widgets on `<KeyRelease>` (filtering out navigation keys and `Return`) in addition to `<FocusOut>` so dependent action buttons always read the latest input.

## 2026-12-04 - Shared Status Bar Collisions Between Action Feedback and Hover Hints
**Learning:** When a single status bar renders both persistent action confirmations/errors and transient pointer-hover/focus hints (`_showing_hover_hint`), updating `status_label` directly from a clicked button leaves `_showing_hover_hint = True`, causing subsequent `<Leave>`/`<FocusOut>` events to overwrite the new confirmation/error with the stale pre-hover text.
**Action:** Route all persistent status updates through a single `_set_status()` helper that clears `_showing_hover_hint` and `_active_hint_text` before updating `status_label`.

## 2026-12-05 - CustomTkinter CTkSlider Keyboard Tab Reachability
**Learning:** `CTkSlider` renders onto an internal `tkinter.Canvas` (`slider._canvas`) with `takefocus=''` by default, so binding `<Left>`/`<Right>` on the slider never enables keyboard Tab navigation or click-to-focus.
**Action:** Configure `slider._canvas.configure(takefocus=1)`, focus `slider._canvas` on `<ButtonPress-1>`, toggle `border_color` on `<FocusIn>`/`<FocusOut>` for a clear focus ring, and wire `<Home>`/`<End>`/`<Up>`/`<Down>` alongside status hints.

## 2026-12-07 - CustomTkinter CTkButton Keyboard Tab Reachability & Activation
**Learning:** Like `CTkSlider`, CustomTkinter's `CTkButton` renders onto an internal `tkinter.Canvas` (`button._canvas`) with `takefocus=''` by default and binds no `<Return>`/`<space>` keys or visible focus ring—so `<FocusIn>`/`<FocusOut>` status hints and `button.focus_set()` (e.g., on the shortcuts dialog Close button) silently fail for keyboard-only users.
**Action:** Configure `button._canvas.configure(takefocus=1)` inside a shared `_bind_button_keyboard` helper wired through `_bind_hint`, toggle a high-contrast `border_width`/`border_color` focus ring on `<FocusIn>`/`<FocusOut>`, bind `<Return>`/`<KP_Enter>`/`<space>` to `button.invoke()`, and restore focus to a neighboring `_canvas` before hiding self-dismissing controls (`clear_custom_img_btn`, `contrast_fix_btn`, or modal dialogs).

## 2026-12-12 - CustomTkinter CTkCheckBox Keyboard Tab Reachability & Toggle
**Learning:** Like `CTkSlider` and `CTkButton`, CustomTkinter's `CTkCheckBox` renders onto an internal `tkinter.Canvas` (`checkbox._canvas`) with `takefocus=''` by default and binds no `<space>`/`<Return>` toggle or focus ring, making the TTS audio toggle unreachable by keyboard Tab.
**Action:** Configure `checkbox._canvas.configure(takefocus=1)` inside `_bind_checkbox_keyboard` wired through `_bind_hint`, highlight `border_color` on `<FocusIn>`/`<FocusOut>`, and bind `<Return>`/`<KP_Enter>`/`<space>` to `checkbox.toggle()`.

## 2026-12-14 - CTkScrollableFrame Does Not Auto-Scroll Keyboard Focus Into View
**Learning:** CustomTkinter's `CTkScrollableFrame` never adjusts `_parent_canvas` scroll offset when a descendant widget receives keyboard focus, leaving below-the-fold controls (`output_textbox`, `generate_btn`, `copy_alt_btn`, `open_output_btn`) off-screen during `Tab`/`Shift+Tab` navigation.
**Action:** Bind `<FocusIn>` on the root window (`add=True`) and scroll `left_frame._parent_canvas.yview_moveto(...)` whenever a focused descendant's bounds extend outside `[yview_top * content_height, yview_bot * content_height]`.

## 2026-12-14 - Theme-Adaptive WCAG AA Semantic Status Colors in CustomTkinter
**Learning:** Raw single-mode Tk colors (`"gray"`, `"red"`, `"green"`) fail WCAG 2.1 AA contrast (`4.5:1`) on CustomTkinter's Light (`gray92`/`#F9F9FA`) and Dark (`gray17`/`gray14`/`#1D1E1E`) surfaces (for instance, `"green"` drops to `2.76:1` in Dark mode).
**Action:** Route all semantic and muted text colors through a `STATUS_COLORS` mapping of `(light_hex, dark_hex)` tuples resolved in `_set_status()` and applied to static muted widgets so Light and Dark modes stay ≥ `5.4:1`.

## 2026-12-16 - CustomTkinter CTkEntry & CTkTextbox Focus Rings Across Validation Resets
**Learning:** `CTkEntry` and `CTkTextbox` render no built-in focus highlight, leaving read-only `output_textbox` (`state="disabled"`, `border_width=0`) completely invisible on Tab focus, and clearing validation red borders directly overwrites active focus rings while the field remains focused.
**Action:** Bind `<FocusIn>`/`<FocusOut>` focus rings through `_bind_text_focus_ring()` with an `is_error` guard, and check `self.focus_get()` before restoring resting border styles when validation errors clear.

## 2026-12-25 - Preventing CTkOptionMenu Dynamic Resizing Overflow in Weighted Grids
**Learning:** CustomTkinter's `CTkOptionMenu` defaults to `dynamic_resizing=True`, so displaying a long custom background filename (`Custom: <filename>`) or long Bible version name widens the dropdown horizontally past its `sticky="ew"` grid cell and clips adjacent controls (such as `clear_custom_img_btn`) off-screen.
**Action:** Set `dynamic_resizing=False` on `sticky="ew"` `CTkOptionMenu` controls and truncate long custom image labels with an ellipsis so grid proportions and adjacent action buttons stay intact.
