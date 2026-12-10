import GObject from 'gi://GObject';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Pango from 'gi://Pango';
import Shell from 'gi://Shell';
import St from 'gi://St';
import Clutter from 'gi://Clutter';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const ICONS = {
    idle: 'audio-input-microphone-symbolic',
    recording: 'media-record-symbolic',
    transcribing: 'emblem-synchronizing-symbolic',
    silent: 'audio-volume-muted-symbolic',
    empty: 'dialog-question-symbolic',
    error: 'dialog-warning-symbolic',
};

const COLORS = {
    recording: '#e01b24',
    transcribing: '#3584e4',
    silent: '#e5a50a',
    empty: '#e5a50a',
    error: '#e01b24',
};

const LABELS = {
    idle: 'GigaAM: готов',
    recording: 'GigaAM: слушаю',
    transcribing: 'GigaAM: распознаю',
    silent: 'GigaAM: микрофон молчит',
    empty: 'GigaAM: ничего не распознано',
    error: 'GigaAM: ошибка',
};

const IDLE_PREVIEW = 'Слушаю…';
const POLL_MS = 150;
const PLAQUE_DEFAULTS = {fontSize: 15, widthPercent: 65, maxHeightPercent: 28};
const PLAQUE_SETTING_KEYS = [
    'plaque-font-size',
    'plaque-width-percent',
    'plaque-max-height-percent',
];

const DictationIndicator = GObject.registerClass(
class DictationIndicator extends PanelMenu.Button {
    _init(settings, extension) {
        super._init(0.0, 'GigaAM Dictation', false);

        this._settings = settings;
        this._extension = extension;
        this._cancelBindingAdded = false;
        this._cancelBindingFailed = false;
        this._finishBindingAdded = false;
        this._finishBindingFailed = false;
        this._undoBindingAdded = false;
        this._undoBindingFailed = false;

        this._icon = new St.Icon({
            icon_name: ICONS.idle,
            style_class: 'system-status-icon',
        });
        this.add_child(this._icon);

        const runtime = GLib.get_user_runtime_dir();
        this._stateFile = GLib.build_filenamev([runtime, 'gigaam-dictation', 'state']);
        this._jsonFile = GLib.build_filenamev([runtime, 'gigaam-dictation', 'state.json']);
        this._pidFile = GLib.build_filenamev([runtime, 'gigaam-dictation', 'daemon.pid']);
        this._state = null;
        this._text = '';
        this._cancelling = false;

        this._buildPlaque();
        this._buildMenu();

        this._plaqueSettingsSignals = [];
        if (this._settings) {
            for (const key of PLAQUE_SETTING_KEYS) {
                this._plaqueSettingsSignals.push(
                    this._settings.connect(`changed::${key}`,
                        () => this._applyPlaqueSettings()));
            }
        }

        this._stageSignals = [
            global.stage.connect('notify::width', () => this._layoutPlaque()),
            global.stage.connect('notify::height', () => this._layoutPlaque()),
        ];

        this._refresh();
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, POLL_MS, () => {
            this._refresh();
            return GLib.SOURCE_CONTINUE;
        });

        this.connect('button-press-event', (_actor, event) => {
            if (event.get_button() === 1) {
                this._cancelling = false;
                this._toggle();
                return Clutter.EVENT_STOP;
            }
            if (event.get_button() === 3) {
                this.menu.toggle();
                return Clutter.EVENT_STOP;
            }
            return Clutter.EVENT_PROPAGATE;
        });
    }

    vfunc_event(event) {
        if (event.type() === Clutter.EventType.BUTTON_PRESS) {
            const button = event.get_button();
            if (button === 1 || button === 3)
                return Clutter.EVENT_PROPAGATE;
        }
        return super.vfunc_event(event);
    }

    _buildMenu() {
        this._statusItem = new PopupMenu.PopupMenuItem('');
        this._statusItem.setSensitive(false);
        this.menu.addMenuItem(this._statusItem);

        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        this._prefsItem = new PopupMenu.PopupMenuItem('Настройки…');
        this._prefsItem.connect('activate', () => this._openPreferences());
        this.menu.addMenuItem(this._prefsItem);

        this._restartItem = new PopupMenu.PopupMenuItem('Перезапустить демон');
        this._restartItem.connect('activate', () => this._restartDaemon());
        this.menu.addMenuItem(this._restartItem);
    }

    _updateMenu(state) {
        if (this._statusItem)
            this._statusItem.label.text = LABELS[state] ?? LABELS.idle;
        if (this._restartItem)
            this._restartItem.setSensitive(state === 'idle');
    }

    _openPreferences() {
        try {
            if (this._extension && typeof this._extension.openPreferences === 'function') {
                this._extension.openPreferences();
                return;
            }
        } catch (e) {
            logError(e, 'GigaAM: failed to open preferences');
        }
        try {
            GLib.spawn_command_line_async(
                'gnome-extensions prefs gigaam-dictation@aero');
        } catch (e) {
            logError(e, 'GigaAM: failed to spawn preferences');
        }
    }

    _restartDaemon() {
        if (this._state !== 'idle')
            return;
        try {
            GLib.spawn_command_line_async(`${this._cli()} restart`);
        } catch (e) {
            logError(e, 'GigaAM: failed to restart daemon');
        }
    }

    _buildPlaque() {
        this._plaque = new St.BoxLayout({
            style_class: 'gigaam-plaque',
            vertical: true,
            reactive: false,
            can_focus: false,
            visible: false,
        });

        this._label = new St.Label({
            style_class: 'gigaam-plaque-label',
            text: IDLE_PREVIEW,
            reactive: false,
            can_focus: false,
        });
        this._label.clutter_text.set_line_wrap(true);
        this._label.clutter_text.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR);

        this._scroll = new St.ScrollView({
            style_class: 'gigaam-plaque-scroll',
            hscrollbar_policy: St.PolicyType.NEVER,
            vscrollbar_policy: St.PolicyType.EXTERNAL,
            reactive: false,
            can_focus: false,
        });
        this._content = new St.BoxLayout({
            vertical: true,
            reactive: false,
            can_focus: false,
        });
        this._content.add_child(this._label);
        this._scroll.set_child(this._content);
        this._plaque.add_child(this._scroll);

        Main.layoutManager.addChrome(this._plaque, {
            affectsInputRegion: false,
            affectsStruts: false,
            trackFullscreen: false,
        });

        this._applyPlaqueSettings();
    }

    _plaqueSettings() {
        if (!this._settings)
            return {...PLAQUE_DEFAULTS};
        return {
            fontSize: this._settings.get_int('plaque-font-size'),
            widthPercent: this._settings.get_int('plaque-width-percent'),
            maxHeightPercent: this._settings.get_int('plaque-max-height-percent'),
        };
    }

    _applyPlaqueSettings() {
        if (!this._label)
            return;
        const {fontSize} = this._plaqueSettings();
        this._label.style = `font-size: ${fontSize}pt;`;
        this._layoutPlaque();
    }

    _layoutPlaque() {
        if (!this._plaque)
            return;
        const monitor = Main.layoutManager.primaryMonitor;
        if (!monitor)
            return;

        const {widthPercent, maxHeightPercent} = this._plaqueSettings();
        const width = Math.round(Math.min(
            Math.max(monitor.width * widthPercent / 100, 320),
            monitor.width - 32));
        const inner = Math.max(200, width - 44);
        this._plaque.set_width(width);
        this._label.set_width(inner);
        this._content.set_width(inner);

        const [, labelNatural] = this._label.get_preferred_height(inner);
        const maxTextHeight = Math.round(monitor.height * maxHeightPercent / 100);
        const textHeight = Math.max(24, Math.min(labelNatural, maxTextHeight));
        this._scroll.set_height(textHeight);

        // Actual plaque height = text viewport + CSS padding and border.
        const themeNode = this._plaque.get_theme_node();
        let padding = 24;
        let border = 2;
        if (themeNode) {
            padding = themeNode.get_padding(St.Side.TOP) +
                themeNode.get_padding(St.Side.BOTTOM);
            border = themeNode.get_border_width(St.Side.TOP) +
                themeNode.get_border_width(St.Side.BOTTOM);
        }
        const height = textHeight + padding + border;

        const x = Math.round(monitor.x + (monitor.width - width) / 2);
        const y = Math.round(Math.max(
            monitor.y + 8,
            monitor.y + monitor.height - height - 72));
        this._plaque.set_position(x, y);
    }

    _readState() {
        try {
            const [, bytes] = GLib.file_get_contents(this._stateFile);
            const text = new TextDecoder('utf-8').decode(bytes).trim();
            return text || 'idle';
        } catch {
            return 'idle';
        }
    }

    _daemonAlive() {
        try {
            const [, bytes] = GLib.file_get_contents(this._pidFile);
            const pid = parseInt(new TextDecoder('utf-8').decode(bytes).trim(), 10);
            if (!Number.isInteger(pid) || pid <= 0)
                return false;
            return GLib.file_test(`/proc/${pid}`, GLib.FileTest.IS_DIR);
        } catch {
            return false;
        }
    }

    _readSnapshot() {
        try {
            const [, bytes] = GLib.file_get_contents(this._jsonFile);
            const data = JSON.parse(new TextDecoder('utf-8').decode(bytes));
            if (data && typeof data.state === 'string' && data.state) {
                if (data.state === 'recording' && !this._daemonAlive())
                    return {state: 'idle', text: ''};
                return {
                    state: data.state,
                    text: typeof data.text === 'string' ? data.text : '',
                };
            }
        } catch {
            // state.json may be absent while the daemon restarts; fall back below
        }
        const state = this._readState();
        if (state === 'recording' && !this._daemonAlive())
            return {state: 'idle', text: ''};
        return {state, text: ''};
    }

    _refresh() {
        const snapshot = this._readSnapshot();
        const state = snapshot.state;
        const text = state === 'recording' ? snapshot.text : '';
        if (state === this._state && text === this._text)
            return;

        this._state = state;
        this._text = text;
        this._icon.icon_name = ICONS[state] ?? ICONS.idle;
        this._icon.style = COLORS[state] ? `color: ${COLORS[state]};` : '';
        this.accessible_name = LABELS[state] ?? LABELS.idle;
        this._updateMenu(state);

        if (state !== 'recording')
            this._cancelling = false;
        this._updatePlaque(state, text);
        const recording = state === 'recording';
        this._syncCancelBinding(recording);
        this._syncFinishBinding(recording);
        this._syncUndoBinding(recording);
    }

    _updatePlaque(state, text) {
        const show = state === 'recording';
        this._plaque.visible = show;
        if (!show) {
            if (this._label.text !== IDLE_PREVIEW) {
                this._label.text = IDLE_PREVIEW;
                this._layoutPlaque();
            }
            return;
        }
        const label = text.trim() ? text : IDLE_PREVIEW;
        if (this._label.text !== label) {
            this._label.text = label;
            this._layoutPlaque();
        }
    }

    _syncCancelBinding(want) {
        if (want) {
            if (this._cancelBindingAdded || this._cancelBindingFailed)
                return;
            try {
                Main.wm.addKeybinding(
                    'cancel-recording',
                    this._settings,
                    Meta.KeyBindingFlags.IGNORE_AUTOREPEAT,
                    Shell.ActionMode.NORMAL,
                    () => this._cancel());
                this._cancelBindingAdded = true;
                this._cancelBindingFailed = false;
            } catch (e) {
                this._cancelBindingFailed = true;
                logError(e, 'GigaAM: failed to add cancel keybinding');
            }
        } else {
            this._cancelBindingFailed = false;
            this._removeCancelBinding();
        }
    }

    _removeCancelBinding() {
        if (!this._cancelBindingAdded)
            return;
        try {
            Main.wm.removeKeybinding('cancel-recording');
        } catch (e) {
            logError(e, 'GigaAM: failed to remove cancel keybinding');
        }
        this._cancelBindingAdded = false;
    }

    _syncFinishBinding(want) {
        if (want) {
            if (this._finishBindingAdded || this._finishBindingFailed)
                return;
            try {
                Main.wm.addKeybinding(
                    'finish-recording',
                    this._settings,
                    Meta.KeyBindingFlags.IGNORE_AUTOREPEAT,
                    Shell.ActionMode.NORMAL,
                    () => this._finish());
                this._finishBindingAdded = true;
                this._finishBindingFailed = false;
            } catch (e) {
                this._finishBindingFailed = true;
                logError(e, 'GigaAM: failed to add finish keybinding');
            }
        } else {
            this._finishBindingFailed = false;
            this._removeFinishBinding();
        }
    }

    _removeFinishBinding() {
        if (!this._finishBindingAdded)
            return;
        try {
            Main.wm.removeKeybinding('finish-recording');
        } catch (e) {
            logError(e, 'GigaAM: failed to remove finish keybinding');
        }
        this._finishBindingAdded = false;
    }

    _syncUndoBinding(want) {
        if (want) {
            if (this._undoBindingAdded || this._undoBindingFailed)
                return;
            try {
                Main.wm.addKeybinding(
                    'undo-phrase',
                    this._settings,
                    Meta.KeyBindingFlags.IGNORE_AUTOREPEAT,
                    Shell.ActionMode.NORMAL,
                    () => this._undo());
                this._undoBindingAdded = true;
                this._undoBindingFailed = false;
            } catch (e) {
                this._undoBindingFailed = true;
                logError(e, 'GigaAM: failed to add undo keybinding');
            }
        } else {
            this._undoBindingFailed = false;
            this._removeUndoBinding();
        }
    }

    _removeUndoBinding() {
        if (!this._undoBindingAdded)
            return;
        try {
            Main.wm.removeKeybinding('undo-phrase');
        } catch (e) {
            logError(e, 'GigaAM: failed to remove undo keybinding');
        }
        this._undoBindingAdded = false;
    }

    _cli() {
        return GLib.build_filenamev([GLib.get_home_dir(), '.local', 'bin', 'gigaam-dictate']);
    }

    _toggle() {
        try {
            GLib.spawn_command_line_async(`${this._cli()} toggle`);
        } catch (e) {
            logError(e, 'GigaAM: failed to run dictate');
        }
    }

    _cancel() {
        if (this._cancelling)
            return;
        try {
            GLib.spawn_command_line_async(`${this._cli()} cancel`);
            this._cancelling = true;
        } catch (e) {
            logError(e, 'GigaAM: failed to run dictate cancel');
        }
    }

    _finish() {
        if (this._cancelling)
            return;
        if (this._state !== 'recording')
            return;
        try {
            GLib.spawn_command_line_async(`${this._cli()} toggle`);
        } catch (e) {
            logError(e, 'GigaAM: failed to run dictate toggle');
        }
    }

    _undo() {
        if (this._cancelling)
            return;
        if (this._state !== 'recording')
            return;
        try {
            GLib.spawn_command_line_async(`${this._cli()} undo`);
        } catch (e) {
            logError(e, 'GigaAM: failed to run dictate undo');
        }
    }

    destroy() {
        this._removeCancelBinding();
        this._removeFinishBinding();
        this._removeUndoBinding();
        this._cancelBindingFailed = false;
        this._finishBindingFailed = false;
        this._undoBindingFailed = false;

        if (this._plaqueSettingsSignals) {
            if (this._settings) {
                for (const id of this._plaqueSettingsSignals)
                    this._settings.disconnect(id);
            }
            this._plaqueSettingsSignals = null;
        }
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = 0;
        }
        if (this._stageSignals) {
            for (const id of this._stageSignals)
                global.stage.disconnect(id);
            this._stageSignals = null;
        }
        if (this._plaque) {
            Main.layoutManager.removeChrome(this._plaque);
            this._plaque.destroy();
            this._plaque = null;
        }
        this._statusItem = null;
        this._prefsItem = null;
        this._restartItem = null;
        this._extension = null;
        super.destroy();
    }
});

export default class GigaAMDictationExtension extends Extension {
    _removeIndicator() {
        const existing = Main.panel.statusArea[this.uuid] ?? this._indicator;
        this._indicator = null;
        if (existing) {
            existing.destroy();
            delete Main.panel.statusArea[this.uuid];
        }
    }

    enable() {
        this._removeIndicator();

        try {
            this._settings = this.getSettings();
        } catch (e) {
            logError(e, 'GigaAM: failed to load settings');
            this._settings = null;
        }

        this._theme = St.ThemeContext.get_for_stage(global.stage).get_theme();
        this._stylesheet = this.dir.get_child('stylesheet.css');
        if (!this._stylesheetLoaded) {
            try {
                this._theme.load_stylesheet(this._stylesheet);
                this._stylesheetLoaded = true;
            } catch (e) {
                logError(e, 'GigaAM: stylesheet load failed');
            }
        }

        this._indicator = new DictationIndicator(this._settings, this);
        Main.panel.addToStatusArea(this.uuid, this._indicator, 0, 'right');
    }

    disable() {
        this._removeIndicator();
        this._settings = null;

        if (this._stylesheetLoaded && this._theme && this._stylesheet) {
            try {
                this._theme.unload_stylesheet(this._stylesheet);
            } catch (e) {
                logError(e, 'GigaAM: stylesheet unload failed');
            }
            this._stylesheetLoaded = false;
        }
        this._theme = null;
        this._stylesheet = null;
    }
}
