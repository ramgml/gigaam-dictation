import Adw from 'gi://Adw';
import Gdk from 'gi://Gdk';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Gtk from 'gi://Gtk';

import {ExtensionPreferences} from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';

const MODEL_NAMES = ['v4_rnnt', 'v4_ctc', 'multilingual_v2_rnnt'];
const MODEL_DEVICES = ['auto', 'cuda', 'cpu'];
const INSERT_MODES = ['paste', 'type', 'clipboard'];
const PASTE_KEYS = ['auto', 'ctrl+v', 'ctrl+shift+v'];
const PLAQUE_KEYS = [
    ['plaque-font-size', 15],
    ['plaque-width-percent', 65],
    ['plaque-max-height-percent', 28],
];
const PREVIEW_TEXT = 'Пример длинного текста в плашке. Он переносится по словам и ' +
    'не должен выходить за пределы максимальной высоты.';

export default class GigaAMPreferences extends ExtensionPreferences {
    fillPreferencesWindow(window) {
        this._window = window;
        this._settings = this.getSettings();
        this._settingsSignals = [];
        this._configFields = [];
        this._restartNotice = null;
        this._configEffective = {};
        this._syncingPlaque = false;
        this._previewProvider = null;
        this._cli = this._findCli();
        this._timeout = GLib.find_program_in_path('timeout');
        this._timeoutKill = this._timeout ? this._timeoutSupportsKill() : false;

        let config = null;
        let error = null;
        if (!this._cli) {
            error = 'Команда gigaam-dictate не найдена. Установите CLI или добавьте ' +
                '~/.local/bin в PATH.';
        } else {
            try {
                config = this._loadConfig();
            } catch (e) {
                error = e.message ?? String(e);
            }
        }

        if (config) {
            this._addModelPage(config);
            this._addAudioPage(config);
            this._addInsertPage(config);
            this._addFeedbackPage(config);
        } else {
            window.add(this._errorPage(error));
        }

        this._addKeysPage();
        this._addPlaquePage();
        if (config)
            this._addApplyPage();

        this._previewProvider = new Gtk.CssProvider();
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(),
            this._previewProvider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION);
        this._updatePreview();

        window.connect('close-request', () => {
            this._cleanup();
            return false;
        });
    }

    _cleanup() {
        for (const id of this._settingsSignals)
            this._settings.disconnect(id);
        this._settingsSignals = [];
        if (this._previewProvider) {
            Gtk.StyleContext.remove_provider_for_display(
                Gdk.Display.get_default(), this._previewProvider);
            this._previewProvider = null;
        }
    }

    _findCli() {
        const found = GLib.find_program_in_path('gigaam-dictate');
        if (found)
            return found;
        const fallback = GLib.build_filenamev([
            GLib.get_home_dir(), '.local', 'bin', 'gigaam-dictate',
        ]);
        if (GLib.file_test(fallback, GLib.FileTest.IS_EXECUTABLE))
            return fallback;
        return null;
    }

    _timeoutSupportsKill() {
        try {
            const proc = Gio.Subprocess.new(
                [this._timeout, '--help'],
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE);
            const [, stdout, stderr] = proc.communicate_utf8(null, null);
            return /(^|\s)-k[, ]/.test(`${stdout ?? ''}${stderr ?? ''}`);
        } catch {
            return false;
        }
    }

    _runCli(args, input = null) {
        const limit = this._timeoutKill ? ['-k', '5', '10'] : ['10'];
        const command = this._timeout
            ? [this._timeout, ...limit, this._cli, ...args]
            : [this._cli, ...args];
        try {
            const proc = Gio.Subprocess.new(
                command,
                Gio.SubprocessFlags.STDIN_PIPE |
                Gio.SubprocessFlags.STDOUT_PIPE |
                Gio.SubprocessFlags.STDERR_PIPE);
            const [, stdout, stderr] = proc.communicate_utf8(input, null);
            const timedOut = !proc.get_successful() &&
                proc.get_if_exited() && proc.get_exit_status() === 124;
            return {
                ok: proc.get_successful(),
                timedOut,
                stdout: stdout ?? '',
                stderr: stderr ?? '',
            };
        } catch (e) {
            return {ok: false, timedOut: false, stdout: '', stderr: e.message ?? String(e)};
        }
    }

    _cliError(result, fallback) {
        if (result.timedOut)
            return 'команда не ответила за 10 секунд';
        return result.stderr.trim() || result.stdout.trim() || fallback;
    }

    _loadConfig() {
        const result = this._runCli(['config', 'show', '--json']);
        if (!result.ok) {
            throw new Error(this._cliError(
                result, 'gigaam-dictate config show завершился с ошибкой'));
        }
        let data;
        try {
            data = JSON.parse(result.stdout);
        } catch (e) {
            throw new Error(`Некорректный JSON от config show: ${e.message ?? e}`);
        }
        if (!data || typeof data.effective !== 'object' || data.effective === null)
            throw new Error('config show не вернул effective');
        this._configEffective = data.effective;
        return data;
    }

    _errorPage(message) {
        const page = new Adw.PreferencesPage({
            title: 'Ошибка',
            icon_name: 'dialog-warning-symbolic',
        });
        const group = new Adw.PreferencesGroup({title: 'Настройки недоступны'});
        const row = new Adw.ActionRow({
            title: 'Не удалось загрузить конфигурацию',
            subtitle: message || 'Неизвестная ошибка',
            subtitle_lines: 5,
        });
        group.add(row);
        page.add(group);
        return page;
    }

    _lookup(key) {
        const [section, name] = key.split('.');
        return this._configEffective[section]?.[name];
    }

    _addConfigField(key, getter) {
        this._configFields.push({key, get: getter});
    }

    _comboRow(title, subtitle, labels, values, current) {
        const row = new Adw.ComboRow({title, subtitle});
        row.model = Gtk.StringList.new(labels);
        const index = values.indexOf(current);
        row.selected = index >= 0 ? index : 0;
        return {row, value: () => values[row.selected]};
    }

    _spinRow(title, subtitle, value, lower, upper, step, digits = 0) {
        const adjustment = new Gtk.Adjustment({
            lower,
            upper,
            value,
            step_increment: step,
            page_increment: step * 10,
        });
        return new Adw.SpinRow({title, subtitle, adjustment, digits});
    }

    _addApplyPage() {
        const page = new Adw.PreferencesPage({
            title: 'Применение',
            icon_name: 'emblem-ok-symbolic',
        });
        const group = new Adw.PreferencesGroup({title: 'Применение настроек'});
        const row = new Adw.ActionRow({
            title: 'Сохранить и перезапустить демон',
            subtitle: 'Настройки модели, записи, вставки и уведомлений применяются после ' +
                'перезапуска. Если демон остановлен, кнопка запускает его.',
        });
        const button = new Gtk.Button({
            label: 'Сохранить и перезапустить',
            valign: Gtk.Align.CENTER,
        });
        button.add_css_class('suggested-action');
        button.connect('clicked', () => this._saveAndRestart());
        row.add_suffix(button);
        row.activatable_widget = button;
        group.add(row);

        const notice = new Adw.ActionRow({
            title: 'Требуется перезапуск демона',
            visible: false,
        });
        notice.add_css_class('warning');
        this._restartNotice = notice;
        group.add(notice);
        page.add(group);
        this._window.add(page);
    }

    _addModelPage(config) {
        const page = new Adw.PreferencesPage({
            title: 'Модель',
            icon_name: 'applications-science-symbolic',
        });
        const group = new Adw.PreferencesGroup({title: 'GigaAM'});
        const name = this._comboRow(
            'Модель', 'v4_rnnt, v4_ctc или multilingual_v2_rnnt',
            MODEL_NAMES, MODEL_NAMES, config.effective.model.name);
        group.add(name.row);
        this._addConfigField('model.name', name.value);

        const device = this._comboRow(
            'Устройство', 'auto, cuda или cpu',
            MODEL_DEVICES, MODEL_DEVICES, config.effective.model.device);
        group.add(device.row);
        this._addConfigField('model.device', device.value);

        page.add(group);
        this._window.add(page);
    }

    _addAudioPage(config) {
        const page = new Adw.PreferencesPage({
            title: 'Запись',
            icon_name: 'audio-input-microphone-symbolic',
        });
        const group = new Adw.PreferencesGroup({title: 'Микрофон'});

        const current = config.effective.audio.source;
        const sources = this._readSources();
        if (sources.length > 0) {
            const choices = [
                {name: 'default', label: 'Системный микрофон'},
                ...sources.map(source => ({name: source.name, label: source.label})),
            ];
            if (!choices.some(choice => choice.name === current))
                choices.push({name: current, label: current});
            let selected = current;
            const initial = choices.find(choice => choice.name === selected) ?? choices[0];
            selected = initial.name;

            const sourceRow = new Adw.ActionRow({
                title: 'Источник',
                subtitle: initial.label,
            });
            const chooseButton = new Gtk.Button({
                label: 'Выбрать…',
                valign: Gtk.Align.CENTER,
            });
            sourceRow.add_suffix(chooseButton);
            sourceRow.activatable_widget = chooseButton;
            sourceRow.tooltip_text = selected;
            group.add(sourceRow);

            const idRow = new Adw.ActionRow({
                title: 'Полный идентификатор источника',
                subtitle: selected,
                subtitle_selectable: true,
                subtitle_lines: 2,
            });
            group.add(idRow);

            const updateSelection = (name, label) => {
                selected = name;
                sourceRow.subtitle = label;
                sourceRow.tooltip_text = name;
                idRow.subtitle = name;
            };
            chooseButton.connect('clicked', () => {
                this._openSourcePicker(choices, selected, updateSelection);
            });
            this._addConfigField('audio.source', () => selected);
        } else {
            const row = new Adw.EntryRow({
                title: 'Источник',
                text: current,
            });
            group.add(row);
            this._addConfigField('audio.source', () => row.text);
        }
        page.add(group);

        const limits = new Adw.PreferencesGroup({title: 'Ограничения'});
        const seconds = this._spinRow(
            'Максимальная запись', 'Секунды, от 5 до 600',
            config.effective.audio.max_seconds, 5, 600, 1);
        limits.add(seconds);
        this._addConfigField('audio.max_seconds', () => Math.round(seconds.value));

        const silence = this._spinRow(
            'Порог тишины', 'Пиковый уровень, от 0 до 32767',
            config.effective.audio.silence_threshold, 0, 32767, 1);
        limits.add(silence);
        this._addConfigField('audio.silence_threshold', () => Math.round(silence.value));
        page.add(limits);

        const phrases = new Adw.PreferencesGroup({title: 'Фразы'});
        const split = this._comboRow(
            'Граница предложения', 'Предложение заканчивается на . ! ? …',
            ['По знаку препинания', 'По паузе'],
            ['punctuation', 'pause'],
            config.effective.audio.phrase_split);
        phrases.add(split.row);
        this._addConfigField('audio.phrase_split', split.value);

        const fallback = this._spinRow(
            'Страховка по тишине', 'Если знака нет, предложение закрывается после такой тишины',
            config.effective.audio.phrase_fallback_ms, 1000, 6000, 100);
        phrases.add(fallback);
        this._addConfigField('audio.phrase_fallback_ms', () => Math.round(fallback.value));

        const pause = this._spinRow(
            'Пауза между фразами',
            'После такой паузы фраза считается завершённой. Действует в режиме «по паузе»',
            config.effective.audio.phrase_pause_ms, 300, 3000, 50);
        phrases.add(pause);
        this._addConfigField('audio.phrase_pause_ms', () => Math.round(pause.value));

        const rms = this._spinRow(
            'Порог речи (RMS)', 'Ниже этого уровня звук считается тишиной',
            config.effective.audio.phrase_rms_threshold, 0, 32767, 10);
        phrases.add(rms);
        this._addConfigField('audio.phrase_rms_threshold', () => Math.round(rms.value));
        page.add(phrases);

        this._window.add(page);
    }

    _openSourcePicker(choices, selected, onSelect) {
        const dialog = new Gtk.Dialog({
            title: 'Источник микрофона',
            modal: true,
            transient_for: this._window,
            default_width: 640,
            default_height: 460,
        });
        dialog.add_button('Закрыть', Gtk.ResponseType.CLOSE);
        dialog.connect('response', () => dialog.close());

        const list = new Gtk.ListBox({
            selection_mode: Gtk.SelectionMode.NONE,
            css_classes: ['boxed-list'],
        });
        for (const choice of choices) {
            const row = new Adw.ActionRow({
                title: choice.label,
                subtitle: choice.name,
            });
            row.subtitle_lines = 2;
            row.subtitle_selectable = true;
            row.activatable = true;
            if (choice.name === selected)
                row.add_suffix(new Gtk.Image({icon_name: 'object-select-symbolic'}));
            row.connect('activated', () => {
                onSelect(choice.name, choice.label);
                dialog.close();
            });
            list.append(row);
        }

        const scrolled = new Gtk.ScrolledWindow({
            vexpand: true,
            hscrollbar_policy: Gtk.PolicyType.NEVER,
        });
        scrolled.set_child(list);
        dialog.get_content_area().append(scrolled);
        dialog.present();
    }

    _sourceLabel(item) {
        const props = item.properties ?? {};
        const candidates = [
            props['device.description'],
            props['node.nick'],
            props['alsa.card_name'],
            props['alsa.name'],
        ];
        for (const value of candidates) {
            if (typeof value === 'string' && value.trim() && value.trim() !== '(null)')
                return value.trim();
        }
        if (typeof item.description === 'string' && item.description.trim() &&
            item.description.trim() !== '(null)')
            return item.description.trim();
        return item.name
            .replace(/^alsa_(input|output)\./, '')
            .replace(/[._]+/g, ' ')
            .trim();
    }

    _readSources() {
        try {
            const proc = Gio.Subprocess.new(
                ['pactl', '-f', 'json', 'list', 'sources'],
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE);
            const [, stdout] = proc.communicate_utf8(null, null);
            if (!proc.get_successful())
                return [];
            const data = JSON.parse(stdout);
            if (!Array.isArray(data))
                return [];
            const sources = data
                .filter(item => item && typeof item.name === 'string')
                .filter(item => !item.name.endsWith('.monitor') && !item.name.includes('.monitor'))
                .map(item => ({
                    name: item.name,
                    label: this._sourceLabel(item),
                    profile: item.properties?.['device.profile.name'] ?? '',
                }));
            const counts = new Map();
            for (const source of sources)
                counts.set(source.label, (counts.get(source.label) ?? 0) + 1);
            const seen = new Map();
            for (const source of sources) {
                if ((counts.get(source.label) ?? 0) < 2)
                    continue;
                const base = source.label;
                const index = (seen.get(base) ?? 0) + 1;
                seen.set(base, index);
                const suffix = source.profile
                    ? `${source.profile}, ${index}`
                    : `${index}`;
                source.label = `${base} (${suffix})`;
            }
            return sources;
        } catch {
            return [];
        }
    }

    _addInsertPage(config) {
        const page = new Adw.PreferencesPage({
            title: 'Вставка',
            icon_name: 'edit-copy-symbolic',
        });
        const group = new Adw.PreferencesGroup({title: 'Способ вставки'});

        const mode = this._comboRow(
            'Режим', 'paste, type или clipboard',
            INSERT_MODES, INSERT_MODES, config.effective.insert.mode);
        group.add(mode.row);
        this._addConfigField('insert.mode', mode.value);

        const keys = this._comboRow(
            'Сочетание вставки', 'auto, ctrl+v или ctrl+shift+v',
            PASTE_KEYS, PASTE_KEYS, config.effective.insert.paste_keys);
        group.add(keys.row);
        this._addConfigField('insert.paste_keys', keys.value);

        const delay = this._spinRow(
            'Пауза перед вставкой', 'Секунды, от 0 до 5',
            config.effective.insert.clipboard_delay, 0, 5, 0.05, 2);
        group.add(delay);
        this._addConfigField('insert.clipboard_delay', () => delay.value);

        const space = new Adw.SwitchRow({
            title: 'Добавлять пробел',
            subtitle: 'Пробел после вставленного текста',
            active: config.effective.insert.append_space,
        });
        group.add(space);
        this._addConfigField('insert.append_space', () => space.active);

        page.add(group);
        this._window.add(page);
    }

    _addFeedbackPage(config) {
        const page = new Adw.PreferencesPage({
            title: 'Обратная связь',
            icon_name: 'preferences-desktop-notification-symbolic',
        });
        const group = new Adw.PreferencesGroup({title: 'Уведомления и звуки'});

        const notifications = new Adw.SwitchRow({
            title: 'Системные уведомления',
            subtitle: 'Показывать уведомления о старте, ошибках и пустой записи',
            active: config.effective.feedback.notifications,
        });
        group.add(notifications);
        this._addConfigField('feedback.notifications', () => notifications.active);

        const sounds = new Adw.SwitchRow({
            title: 'Звуки',
            subtitle: 'Короткие звуки старта и остановки',
            active: config.effective.feedback.sounds,
        });
        group.add(sounds);
        this._addConfigField('feedback.sounds', () => sounds.active);

        page.add(group);
        this._window.add(page);
    }

    _collectPatch() {
        const patch = {};
        for (const field of this._configFields) {
            const value = field.get();
            const original = this._lookup(field.key);
            const same = typeof value === 'number' && typeof original === 'number'
                ? Math.abs(value - original) < 1e-9
                : value === original;
            if (same)
                continue;
            const [section, name] = field.key.split('.');
            if (!patch[section])
                patch[section] = {};
            patch[section][name] = value;
        }
        return patch;
    }

    _saveAndRestart() {
        const patch = this._collectPatch();
        if (Object.keys(patch).length > 0) {
            const result = this._runCli(['config', 'write', '--json'], JSON.stringify(patch));
            if (!result.ok) {
                this._showError(
                    'Не удалось сохранить настройки',
                    this._cliError(result, 'config write завершился с ошибкой'));
                return;
            }
            for (const [section, values] of Object.entries(patch)) {
                if (!this._configEffective[section])
                    this._configEffective[section] = {};
                Object.assign(this._configEffective[section], values);
            }
        }

        const status = this._runCli(['status']);
        const state = status.stdout.trim();
        const stopped = state === 'not running' ||
            (state === '' && !status.timedOut);
        if (!stopped && !status.ok) {
            this._setRestartNotice(true);
            this._showError('Не удалось узнать состояние демона',
                this._cliError(status, 'gigaam-dictate status завершился с ошибкой'));
            return;
        }
        if (state === 'recording' || state === 'transcribing') {
            this._confirmRestart();
            return;
        }
        this._restartDaemon();
    }

    _confirmRestart() {
        const dialog = new Adw.MessageDialog({
            transient_for: this._window,
            modal: true,
            heading: 'Идёт запись',
            body: 'Текущая запись будет отменена, если перезапустить демон сейчас.',
        });
        dialog.add_response('cancel', 'Отмена');
        dialog.add_response('restart', 'Перезапустить');
        dialog.set_response_appearance('restart', Adw.ResponseAppearance.DESTRUCTIVE);
        dialog.set_close_response('cancel');
        dialog.set_default_response('cancel');
        dialog.connect('response', (_dialog, response) => {
            dialog.close();
            if (response === 'restart') {
                this._restartDaemon();
            } else {
                this._setRestartNotice(true);
                this._window.add_toast(new Adw.Toast({
                    title: 'Настройки сохранены, требуется перезапуск демона',
                }));
            }
        });
        dialog.present(this._window);
    }

    _restartDaemon() {
        const result = this._runCli(['restart']);
        if (!result.ok) {
            this._setRestartNotice(true);
            this._showError(
                'Не удалось перезапустить демон',
                this._cliError(result, 'gigaam-dictate restart завершился с ошибкой'));
            return;
        }
        this._setRestartNotice(false);
        this._window.add_toast(new Adw.Toast({title: 'Демон перезапущен'}));
    }

    _setRestartNotice(visible) {
        if (this._restartNotice)
            this._restartNotice.visible = visible;
    }

    _showError(heading, body) {
        const dialog = new Adw.MessageDialog({
            transient_for: this._window,
            modal: true,
            heading,
            body: body || 'Неизвестная ошибка',
        });
        dialog.add_response('close', 'Закрыть');
        dialog.set_close_response('close');
        dialog.present(this._window);
    }

    _addKeysPage() {
        const page = new Adw.PreferencesPage({
            title: 'Клавиши',
            icon_name: 'preferences-desktop-keyboard-symbolic',
        });
        const group = new Adw.PreferencesGroup({
            title: 'Глобальные клавиши',
            description: 'Действуют только во время записи.',
        });
        this._addShortcutRow(group, 'cancel-recording', 'Отмена записи');
        this._addShortcutRow(group, 'finish-recording', 'Завершение записи');
        this._addShortcutRow(group, 'undo-phrase', 'Удалить предыдущую фразу');
        page.add(group);
        this._window.add(page);
    }

    _firstAccel(key) {
        const values = this._settings.get_strv(key);
        return values.length > 0 ? values[0] : '';
    }

    _shortcutKeys() {
        return ['cancel-recording', 'finish-recording', 'undo-phrase'];
    }

    _setShortcut(key, accelerator) {
        for (const other of this._shortcutKeys()) {
            if (other === key)
                continue;
            if (this._settings.get_strv(other)[0] === accelerator) {
                this._showError(
                    'Сочетание уже занято',
                    `«${accelerator}» уже назначено другому действию. ` +
                    'Сначала измените его или нажмите «Сбросить».');
                return false;
            }
        }
        this._settings.set_strv(key, [accelerator]);
        return true;
    }

    _addShortcutRow(group, key, title) {
        const row = new Adw.ActionRow({title, subtitle: 'Нажмите «Изменить», чтобы задать сочетание.'});
        const shortcut = new Gtk.ShortcutLabel({
            accelerator: this._firstAccel(key),
            disabled_text: 'не задано',
        });
        const edit = new Gtk.Button({label: 'Изменить', valign: Gtk.Align.CENTER});
        const reset = new Gtk.Button({label: 'Сбросить', valign: Gtk.Align.CENTER});
        edit.connect('clicked', () => this._editShortcut(key, title));
        reset.connect('clicked', () => this._settings.reset(key));
        row.add_suffix(shortcut);
        row.add_suffix(edit);
        row.add_suffix(reset);
        group.add(row);

        this._settingsSignals.push(this._settings.connect(`changed::${key}`, () => {
            shortcut.accelerator = this._firstAccel(key);
        }));
    }

    _editShortcut(key, title) {
        const dialog = new Gtk.Window({
            title: 'Сочетание клавиш',
            modal: true,
            transient_for: this._window,
            default_width: 360,
            default_height: 180,
        });
        const box = new Gtk.Box({
            orientation: Gtk.Orientation.VERTICAL,
            spacing: 12,
            margin_top: 18,
            margin_bottom: 18,
            margin_start: 18,
            margin_end: 18,
        });
        const label = new Gtk.Label({
            label: `Нажмите сочетание для «${title}»`,
            wrap: true,
        });
        const hint = new Gtk.Label({
            label: 'Esc закрывает окно без сохранения; кнопка Esc назначает Escape',
        });
        hint.add_css_class('dim-label');
        const cancel = new Gtk.Button({
            label: 'Отмена',
            halign: Gtk.Align.CENTER,
            can_focus: false,
        });
        cancel.connect('clicked', () => dialog.close());
        const assignEsc = new Gtk.Button({
            label: 'Esc',
            halign: Gtk.Align.CENTER,
            can_focus: false,
        });
        assignEsc.connect('clicked', () => {
            if (this._setShortcut(key, 'Escape'))
                dialog.close();
        });
        const buttonRow = new Gtk.Box({
            orientation: Gtk.Orientation.HORIZONTAL,
            spacing: 8,
            halign: Gtk.Align.CENTER,
        });
        buttonRow.append(assignEsc);
        buttonRow.append(cancel);
        box.append(label);
        box.append(hint);
        box.append(buttonRow);
        dialog.set_child(box);

        const controller = new Gtk.EventControllerKey();
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE);
        controller.connect('key-pressed', (_controller, keyval, _keycode, state) => {
            if (keyval === Gdk.KEY_Escape) {
                dialog.close();
                return Gdk.EVENT_STOP;
            }
            const modifiers = state & (
                Gdk.ModifierType.CONTROL_MASK |
                Gdk.ModifierType.SHIFT_MASK |
                Gdk.ModifierType.ALT_MASK |
                Gdk.ModifierType.SUPER_MASK);
            if (!Gtk.accelerator_valid(keyval, modifiers))
                return Gdk.EVENT_PROPAGATE;
            const accelerator = Gtk.accelerator_name(keyval, modifiers);
            if (!accelerator)
                return Gdk.EVENT_PROPAGATE;
            if (!this._setShortcut(key, accelerator))
                return Gdk.EVENT_STOP;
            dialog.close();
            return Gdk.EVENT_STOP;
        });
        dialog.add_controller(controller);
        dialog.present();
    }

    _addPlaquePage() {
        const page = new Adw.PreferencesPage({
            title: 'Плашка',
            icon_name: 'preferences-desktop-display-symbolic',
        });
        const group = new Adw.PreferencesGroup({
            title: 'Размеры',
            description: 'Проценты считаются от размера монитора. Высота текста автоматическая до максимума.',
        });

        this._fontRow = this._spinRow(
            'Размер шрифта', 'Пункты, от 10 до 36',
            this._settings.get_int('plaque-font-size'), 10, 36, 1);
        this._widthRow = this._spinRow(
            'Ширина', 'Процент ширины монитора, от 30 до 100',
            this._settings.get_int('plaque-width-percent'), 30, 100, 1);
        this._heightRow = this._spinRow(
            'Максимальная высота', 'Процент высоты монитора, от 10 до 80',
            this._settings.get_int('plaque-max-height-percent'), 10, 80, 1);
        group.add(this._fontRow);
        group.add(this._widthRow);
        group.add(this._heightRow);

        this._fontRow.connect('notify::value', () => {
            if (!this._syncingPlaque)
                this._settings.set_int('plaque-font-size', Math.round(this._fontRow.value));
        });
        this._widthRow.connect('notify::value', () => {
            if (!this._syncingPlaque)
                this._settings.set_int('plaque-width-percent', Math.round(this._widthRow.value));
        });
        this._heightRow.connect('notify::value', () => {
            if (!this._syncingPlaque) {
                this._settings.set_int('plaque-max-height-percent',
                    Math.round(this._heightRow.value));
            }
        });

        for (const [key] of PLAQUE_KEYS) {
            this._settingsSignals.push(this._settings.connect(`changed::${key}`, () => {
                this._syncPlaqueControls();
                this._updatePreview();
            }));
        }
        page.add(group);

        const resetGroup = new Adw.PreferencesGroup();
        const resetRow = new Adw.ActionRow({title: 'Сбросить размеры плашки'});
        const resetButton = new Gtk.Button({label: 'Сбросить', valign: Gtk.Align.CENTER});
        resetButton.connect('clicked', () => {
            for (const [key] of PLAQUE_KEYS)
                this._settings.reset(key);
            this._syncPlaqueControls();
            this._updatePreview();
        });
        resetRow.add_suffix(resetButton);
        resetRow.activatable_widget = resetButton;
        resetGroup.add(resetRow);
        page.add(resetGroup);

        const previewGroup = new Adw.PreferencesGroup({
            title: 'Предпросмотр',
            description: 'Так текст будет выглядеть в плашке.',
        });
        const previewRow = new Adw.PreferencesRow({activatable: false});
        const previewBox = new Gtk.Box({
            orientation: Gtk.Orientation.VERTICAL,
            margin_top: 12,
            margin_bottom: 12,
            margin_start: 12,
            margin_end: 12,
        });
        this._previewLabel = new Gtk.Label({
            label: PREVIEW_TEXT,
            wrap: true,
            xalign: 0,
            css_classes: ['gigaam-prefs-preview'],
        });
        previewBox.append(this._previewLabel);
        previewRow.set_child(previewBox);
        previewGroup.add(previewRow);
        page.add(previewGroup);

        this._window.add(page);
        this._syncPlaqueControls();
    }

    _syncPlaqueControls() {
        this._syncingPlaque = true;
        this._fontRow.value = this._settings.get_int('plaque-font-size');
        this._widthRow.value = this._settings.get_int('plaque-width-percent');
        this._heightRow.value = this._settings.get_int('plaque-max-height-percent');
        this._syncingPlaque = false;
    }

    _updatePreview() {
        if (!this._previewProvider || !this._previewLabel)
            return;
        const size = this._settings.get_int('plaque-font-size');
        const width = this._settings.get_int('plaque-width-percent');
        this._previewProvider.load_from_string(
            `label.gigaam-prefs-preview { font-size: ${size}pt; }`);
        const previewWidth = Math.round(Math.min(Math.max(640 * width / 100, 320), 640));
        this._previewLabel.set_size_request(previewWidth, -1);
    }
}
