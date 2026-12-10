# GigaAM Dictation

Голосовой ввод промтов на ноутбуке: нажал хоткей → сказал → нажал ещё раз → текст вставлен в активное поле. Во время речи распознанные слова появляются в немодальной плашке поверх всех окон, а поле ввода не меняется до остановки.

Модель — [GigaAM v4](https://github.com/salute-developers/GigaAM) (Sber, MIT), 238M параметров, работает на GPU через CUDA. Модель загружается один раз в фоновый демон, поэтому распознавание занимает доли секунды и не грузит систему при каждом нажатии.

Замеры на этом ноутбуке: загрузка модели ~2 с, распознавание 11-секундной фразы ~0.6 с, занятая видеопамять ~475 МБ.

## Железо

Проверено на этом ноутбуке: i7-12700H, 32 ГБ RAM, RTX 3070 Ti Laptop 8 ГБ. Модель занимает ~1 ГБ VRAM, свободной памяти хватает с запасом.

## Установка (уже выполнена)

```bash
cd ~/apps/gigaam-dictation
uv venv --python 3.12 .venv
uv pip install --python .venv torch torchaudio --index-url https://download.pytorch.org/whl/cu128
uv pip install --python .venv -e vendor/GigaAM
```

Сервис и хоткей:

```bash
systemctl --user daemon-reload
systemctl --user enable --now gigaam-dictate
```

Хоткей `Ctrl+Alt+Space` добавлен в GNOME как пользовательский шорткат (Настройки → Клавиатура → Дополнительные сочетания клавиш). Проверить:

```bash
gsettings get org.gnome.settings-daemon.plugins.media-keys custom-keybinding:/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom2/ binding
```

## Установка из репозитория

Структура репозитория:

- `daemon.py` — демон: запись, потоковое распознавание, вставка текста.
- `dictate` — CLI и клиент сокета.
- `tests/` — smoke-тест и тесты протокола на fake stream.
- `extension/` — исходники GNOME Shell расширения.
- `vendor/GigaAM` — сторонняя библиотека GigaAM с одним локальным патчем.

### Расширение

```bash
mkdir -p ~/.local/share/gnome-shell/extensions/gigaam-dictation@aero
cp -r extension/. ~/.local/share/gnome-shell/extensions/gigaam-dictation@aero/
glib-compile-schemas ~/.local/share/gnome-shell/extensions/gigaam-dictation@aero/schemas
gnome-extensions enable gigaam-dictation@aero
```

После установки перезапустите Shell: `Alt+F2` → `r` → `Enter`.

### Демон

```bash
python3 -m venv .venv
.venv/bin/pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128
.venv/bin/pip install -e vendor/GigaAM
install -m 755 dictate ~/.local/bin/gigaam-dictate
```

Юнит systemd `~/.config/systemd/user/gigaam-dictate.service`:

```ini
[Unit]
Description=GigaAM voice dictation daemon
PartOf=graphical-session.target
After=graphical-session.target

[Service]
Type=simple
ExecStart=%h/apps/gigaam-dictation/.venv/bin/python %h/apps/gigaam-dictation/daemon.py
Restart=on-failure
RestartSec=3
TimeoutStopSec=10
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=graphical-session.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now gigaam-dictate
```

### Сторонний код и лицензия

`vendor/GigaAM` — сторонний код под лицензией MIT, upstream:
https://github.com/salute-developers/GigaAM. Локальный патч описан в
`vendor/GigaAM/VENDOR.md`.

Код проекта — все права сохранены, лицензия не выбрана. `vendor/GigaAM` — MIT.

## Использование

1. Поставьте курсор в поле ввода (чат, браузер, терминал).
2. `Ctrl+Alt+Space` — короткий звук, виджет в панели становится красной точкой. Внизу экрана появляется плашка «Слушаю…».
3. Говорите. Последнее слово появляется в плашке сразу, как только модель его распознала, и может дописываться по мере речи; итоговый текст по-прежнему распознаётся из WAV. Фокус и ввод в активном поле не меняются.
4. `Ctrl+Alt+Space` или `Enter` — запись останавливается, демон распознаёт сохранённый WAV и вставляет весь текст через Ctrl+V (в терминалах — Ctrl+Shift+V автоматически). Плашка скрывается. Пока идёт запись, `Enter` не доходит до активного приложения; после остановки работает как обычно.
5. `Esc` во время записи отменяет сессию. Демон останавливает запись, удаляет аудио и распознанный текст, плашка скрывается. Текст не вставляется, буфер обмена не меняется.

Клик по виджету в панели работает как хоткей. Вне записи `Esc` и `Enter` работают как обычно.

Виджет в верхней панели рядом с часами показывает состояние и работает как кнопка:

- микрофон — готов;
- красная точка — слушаю;
- синяя синхронизация — распознаю;
- жёлтый динамик/вопрос — микрофон молчит или ничего не распознано;
- красный треугольник — ошибка.

Дополнительно:

```bash
gigaam-dictate status                 # состояние демона
gigaam-dictate cancel                 # отменить текущую запись без вставки
gigaam-dictate file recording.ogg     # распознать готовый файл и вставить текст
systemctl --user restart gigaam-dictate
journalctl --user -u gigaam-dictate -f
```

Симлинк `gigaam-dictate` → `dictate` лежит в `~/.local/bin`.

## Настройки

`~/.config/gigaam-dictation/config.toml`:

- `model.name` — `v4_rnnt` (по умолчанию), `v4_ctc`, `multilingual_v2_rnnt` (21 язык).
- `insert.mode` — `paste` (по умолчанию), `type` (печатать посимвольно), `clipboard` (только в буфер).
- `insert.paste_keys` — `auto` / `ctrl+v` / `ctrl+shift+v`.
- `audio.source` — имя источника PipeWire/Pulse, `default` — системный микрофон.
- `feedback.notifications` — системные уведомления (по умолчанию выключены, состояние показывает виджет).
- `feedback.sounds` — короткие звуки старта/остановки.

После правки: `systemctl --user restart gigaam-dictate`.

## Как это устроено

`daemon.py` держит сокет `$XDG_RUNTIME_DIR/gigaam-dictation/daemon.sock` и загруженную модель.
`dictate` — тонкий клиент: посылает `toggle`, демон запускает один `ffmpeg -f pulse` (16 кГц, моно)
и читает PCM из его stdout в фоновом потоке.

Демон пишет два файла состояния:

- `state` — одно слово: `idle`, `recording`, `transcribing`, `empty`, `silent` или `error`;
- `state.json` — объект `{"state", "text", "session", "updated"}`.

Оба файла заменяют атомарно через временный файл. Поле `text` содержит завершённые слова текущей
сессии, поле `session` — номер поколения сессии. Расширение читает `state.json` с опросом 150 мс,
поэтому плашка не забирает фокус и не мешает вводу.

Пока идёт запись, reader пишет тот же звук в WAV и передаёт порции в `gigaam.GigaAMStreaming`
с контекстом 160 мс. Обёртка создаётся вокруг уже загруженной модели, вторая копия модели не грузится.
Промежуточный текст берут по всем декодированным токенам, включая хвостовое ещё не завершённое слово.
Пиковый уровень считают по тем же порциям для проверки тишины.

По второму нажатию демон останавливает `ffmpeg`, ждёт reader и распознаёт сохранённый WAV обычным
`transcribe_path()`. Итоговый текст вставляют один раз через `xclip` + `xdotool`.
Команда `cancel` увеличивает номер сессии, поэтому запоздалые результаты старого reader не обновляют
плашку и не вставляют текст.

## Если что-то не так

- **Хоткей не срабатывает** — проверьте привязку в Настройках GNOME и что `gsd-media-keys` запущен; как обходной путь запустите `gigaam-dictate toggle` из терминала или повесьте шорткат на другую комбинацию.
- **«Микрофон молчит»** — выбран источник, который отдаёт тишину. Проверьте Настройки → Звук → Вход: на этом ноутбуке по умолчанию стоял USB-донгл ROG, у которого микрофон не активен. Рабочий — микрофон гарнитуры G435.
- **Нет звука с микрофона** — проверьте `pactl get-default-source` и `audio.source`.
- **Демон не стартует** — `journalctl --user -u gigaam-dictate -n 50`; чаще всего не хватает VRAM или CUDA-драйвера (при OOM демон сам пробует CPU).
- **Вставляется не туда** — фокус мог уйти; текст остаётся в буфере обмена, вставьте вручную.
- **Нужен другой хоткей** — поменяйте в настройках GNOME, команда остаётся `~/.local/bin/gigaam-dictate toggle`.
- **Демон упал во время записи** — расширение само скрывает плашку и снимает привязки Esc и Enter по мёртвому `daemon.pid`; запустите `systemctl --user restart gigaam-dictate`.

## Виджет в панели

Индикатор — GNOME Shell расширение `gigaam-dictation@aero`:

```text
~/.local/share/gnome-shell/extensions/gigaam-dictation@aero/
```

Оно добавлено в `org.gnome.shell enabled-extensions` и ставится в правую часть панели (рядом с часами).
После установки или правки расширения оболочку нужно один раз перезапустить: `Alt+F2` → `r` → `Enter`
(на X11 окна и приложения остаются на месте) либо выйти и войти снова.

Клик по иконке — то же самое, что хоткей. Расширение читает `state.json` как единый снимок
`state` и `text`. Плоский файл `state` используется только как fallback, если JSON отсутствует
или повреждён, например во время перезапуска демона. Поэтому D-Bus и лишние зависимости не нужны.

Плашка — отдельное окно поверх всех окон: тёмный полупрозрачный фон, ширина около 65% экрана,
перенос строк и прокрутка при длинном тексте. Она не забирает фокус, клики и ввод. Стили лежат
в `stylesheet.css` рядом с `extension.js`.

Пока идёт запись, расширение временно регистрирует привязки Shell `cancel-recording` и
`finish-recording` через `Main.wm.addKeybinding`. Клавиши заданы в схеме
`org.gnome.shell.extensions.gigaam-dictation`: ключ `cancel-recording`, по умолчанию `['Escape']`,
и ключ `finish-recording`, по умолчанию `['Return']`. Схема лежит в папке `schemas/` установленного
расширения и скомпилирована в `gschemas.compiled`. `Escape` вызывает `gigaam-dictate cancel`,
`Enter` — `gigaam-dictate toggle`. После stop, cancel, error, disable и destroy расширение вызывает
`Main.wm.removeKeybinding`, поэтому вне записи `Esc` и `Enter` работают как обычно. Если регистрация
привязки не удалась, расширение пишет ошибку в журнал и продолжает работу.

Посмотреть или изменить клавишу отмены и завершения:

```bash
gsettings --schemadir ~/.local/share/gnome-shell/extensions/gigaam-dictation@aero/schemas \
  get org.gnome.shell.extensions.gigaam-dictation cancel-recording
gsettings --schemadir ~/.local/share/gnome-shell/extensions/gigaam-dictation@aero/schemas \
  set org.gnome.shell.extensions.gigaam-dictation cancel-recording "['<Control>Escape']"
gsettings --schemadir ~/.local/share/gnome-shell/extensions/gigaam-dictation@aero/schemas \
  get org.gnome.shell.extensions.gigaam-dictation finish-recording
```

После смены клавиши перезагрузите расширение или Shell: `Alt+F2` → `r` → `Enter`.

Если копируете расширение вручную, один раз скомпилируйте схему настроек:

```bash
glib-compile-schemas ~/.local/share/gnome-shell/extensions/gigaam-dictation@aero/schemas
```

## Разработка

- `tests/smoke_test.py` — загрузка модели и распознавание короткого примера; аудио скачивается автоматически.
- `tests/test_streaming_protocol.py` — протокол состояния, дедупликация слов и отмена на fake stream, без микрофона и без загрузки модели.
- `tests/test_paste.py` — окно-приёмник для проверки вставки: запустить, сфокусировать, затем `gigaam-dictate file <audio-path>`.

## Перенос на другие ОС

Готовые задания для агента на целевой машине:

- [Windows](docs/port-windows.md)
- [macOS](docs/port-macos.md)
