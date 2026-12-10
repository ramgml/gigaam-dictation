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
- `config.py` — проверка, загрузка и запись конфигурации.
- `config.example.toml` — пример конфига со всеми параметрами.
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
ln -sf "$PWD/dictate" ~/.local/bin/gigaam-dictate
```

CLI должен быть симлинком на `dictate` из репозитория: рядом лежит `config.py`.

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
RestartPreventExitStatus=2
TimeoutStopSec=10
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=graphical-session.target
```

При неверном конфиге демон завершается с кодом 2, systemd не перезапускает его бесконечно,
ошибка видна в `journalctl --user -u gigaam-dictate`.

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
5. Во время записи `Backspace` удаляет последнюю фразу — текущее предложение или только что закончившееся. Если текущего текста нет, удаляется предыдущее предложение. В режиме `punctuation` фраза — это предложение: она закрывается по знаку `.`, `!`, `?` или `…`, а без знака — по страховочной тишине. Повторные нажатия удаляют фразы по одной с конца. Удалённая фраза не попадает в итоговую вставку.
6. `Esc` во время записи отменяет сессию. Демон останавливает запись, удаляет аудио и распознанный текст, плашка скрывается. Текст не вставляется, буфер обмена не меняется.

Клик по виджету в панели работает как хоткей. Вне записи `Esc`, `Enter` и `Backspace` работают как обычно.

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
gigaam-dictate undo                   # удалить последнюю фразу
gigaam-dictate level 3                # измерить фон микрофона и пороги речи
gigaam-dictate file recording.ogg     # распознать готовый файл и вставить текст
systemctl --user restart gigaam-dictate
journalctl --user -u gigaam-dictate -f
```

Симлинк `gigaam-dictate` → `dictate` лежит в `~/.local/bin`.

`gigaam-dictate level [seconds]` записывает 1–30 секунд (по умолчанию 3) с того же источника,
что и демон, и печатает фон (20-й перцентиль RMS по 100-мс окнам), медиану, пик и рекомендации
для `audio.phrase_rms_threshold` и `audio.phrase_noise_ratio`. Временный файл не создаётся.
Если идёт запись, команда печатает `busy`. Чтобы шумный микрофон не мешал удалению фраз,
поставьте рекомендованный порог: `gigaam-dictate config set audio.phrase_rms_threshold <фон>`.

## Настройки

Пользовательский файл: `~/.config/gigaam-dictation/config.toml`. Путь учитывает
`XDG_CONFIG_HOME`.

| Ключ | Тип | По умолчанию | Допустимые значения |
|---|---|---|---|
| `model.name` | str | `v4_rnnt` | `v4_rnnt`, `v4_ctc`, `multilingual_v2_rnnt` |
| `model.device` | str | `auto` | `auto`, `cuda`, `cpu` |
| `audio.source` | str | `default` | непустая строка: имя источника PipeWire/Pulse |
| `audio.max_seconds` | int | `180` | 5–600 |
| `audio.silence_threshold` | int | `50` | 0–32767 |
| `audio.phrase_pause_ms` | int | `800` | 300–3000 |
| `audio.phrase_rms_threshold` | int | `300` | 0–32767 |
| `audio.phrase_noise_ratio` | float | `2.5` | 1.2–10.0 |
| `audio.phrase_split` | str | `punctuation` | `punctuation`, `pause` |
| `audio.phrase_fallback_ms` | int | `2500` | 1000–6000 |
| `insert.mode` | str | `paste` | `paste`, `type`, `clipboard` |
| `insert.paste_keys` | str | `auto` | `auto`, `ctrl+v`, `ctrl+shift+v` |
| `insert.clipboard_delay` | float | `0.35` | 0–5 |
| `insert.append_space` | bool | `false` | `true` / `false` |
| `feedback.notifications` | bool | `true` | `true` / `false` |
| `feedback.sounds` | bool | `true` | `true` / `false` |

`audio.phrase_split` задаёт границу фразы. В режиме `punctuation` (по умолчанию) фраза — это
предложение: она закрывается по знаку `.`, `!`, `?` или `…` и попадает под Backspace целиком.
В режиме `pause` фраза закрывается по паузе `audio.phrase_pause_ms`. Адаптивный фон и порог
речи работают в обоих режимах.

`audio.phrase_pause_ms` — пауза, после которой фраза считается завершённой; действует только
в режиме `pause`.
`audio.phrase_fallback_ms` — страховка в режиме `punctuation`: если знака нет, предложение
закрывается после такой тишины (по умолчанию 2.5 с). Пауза короче не закрывает предложение.
`audio.phrase_rms_threshold` — нижняя граница порога речи; основной порог адаптивный и равен
`max(phrase_rms_threshold, фон * phrase_noise_ratio)`, где фон — 20-й перцентиль RMS за последние
3 секунды. Порог подстраивается под шум микрофона, поэтому шумный встроенный микрофон больше не
превращает каждую паузу в бесконечную фразу. `audio.phrase_noise_ratio` — во сколько раз порог
речи выше фона; значение ниже 1.2 не даёт запаса, выше 10.0 требует очень громкой речи.

Неизвестные секции и ключи, неверные типы и значения отклоняются с сообщением и путём к файлу.
Демон при таком конфиге завершается с ошибкой в stderr.

Команды:

```bash
gigaam-dictate config path                  # путь к пользовательскому config.toml
gigaam-dictate config show                  # эффективные значения
gigaam-dictate config show --json           # path, effective, user
gigaam-dictate config check                 # ok либо ошибка
gigaam-dictate config set insert.mode clipboard
gigaam-dictate config write --json < partial.json
```

`config set` меняет один ключ и сохраняет остальные пользовательские ключи.
`config write --json` принимает частичный JSON вида `{"audio": {"max_seconds": 30}}`
и сохраняет только переданные ключи, не добавляя defaults.

`config set`, `config write --json` и сохранение из окна настроек перезаписывают пользовательский
`config.toml`. Комментарии и порядок ключей при этом не сохраняются.

Пример со всеми параметрами: `config.example.toml`. Скопируйте его в
`~/.config/gigaam-dictation/config.toml` и перезапустите демон:

```bash
systemctl --user restart gigaam-dictate
```

## Как это устроено

`daemon.py` держит сокет `$XDG_RUNTIME_DIR/gigaam-dictation/daemon.sock` и загруженную модель.
`dictate` — тонкий клиент: посылает `toggle`, демон запускает один `ffmpeg -f pulse` (16 кГц, моно)
и читает PCM из его stdout в фоновом потоке.

Демон пишет два файла состояния:

- `state` — одно слово: `idle`, `recording`, `transcribing`, `empty`, `silent` или `error`;
- `state.json` — объект `{"state", "text", "session", "updated"}`.

Оба файла заменяют атомарно через временный файл. Поле `text` содержит распознанные слова
текущей сессии, включая хвостовое ещё не завершённое слово, поле `session` — номер поколения сессии.
Расширение читает `state.json` с опросом 150 мс, поэтому плашка не забирает фокус и не мешает вводу.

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
- **Демон упал во время записи** — расширение само скрывает плашку и снимает привязки Esc, Enter и Backspace по мёртвому `daemon.pid`; запустите `systemctl --user restart gigaam-dictate`.

## Виджет в панели

Индикатор — GNOME Shell расширение `gigaam-dictation@aero`:

```text
~/.local/share/gnome-shell/extensions/gigaam-dictation@aero/
```

Оно добавлено в `org.gnome.shell enabled-extensions` и ставится в правую часть панели (рядом с часами).
После установки или правки расширения оболочку нужно один раз перезапустить: `Alt+F2` → `r` → `Enter`
(на X11 окна и приложения остаются на месте) либо выйти и войти снова.

Левый клик по иконке — старт или остановка записи, как хоткей. Правый клик открывает меню возле значка: статус
(«GigaAM: готов», «GigaAM: слушаю», «GigaAM: распознаю» и другие), «Настройки…» и
«Перезапустить демон». Перезапуск недоступен, пока идёт запись или распознавание.
Расширение читает `state.json` как единый снимок
`state` и `text`. Плоский файл `state` используется только как fallback, если JSON отсутствует
или повреждён, например во время перезапуска демона. Поэтому D-Bus и лишние зависимости не нужны.

Плашка — отдельное окно поверх всех окон: тёмный полупрозрачный фон, перенос строк и прокрутка
при длинном тексте. Ширина, размер шрифта и максимальная высота задаются в окне настроек.
Ширина и высота считаются в процентах от монитора, высота текста автоматическая до максимума.
Плашка не забирает фокус, клики и ввод. Стили лежат в `stylesheet.css` рядом с `extension.js`.

Пока идёт запись, расширение временно регистрирует привязки Shell `cancel-recording`,
`finish-recording` и `undo-phrase` через `Main.wm.addKeybinding`. Клавиши заданы в схеме
`org.gnome.shell.extensions.gigaam-dictation`: ключ `cancel-recording`, по умолчанию `['Escape']`,
`finish-recording` — `['Return']`, `undo-phrase` — `['BackSpace']`. Схема лежит в папке `schemas/`
установленного расширения и скомпилирована в `gschemas.compiled`. `Escape` вызывает
`gigaam-dictate cancel`, `Enter` — `gigaam-dictate toggle`, `Backspace` — `gigaam-dictate undo`.
После stop, cancel, error, disable и destroy расширение вызывает `Main.wm.removeKeybinding`,
поэтому вне записи `Esc`, `Enter` и `Backspace` работают как обычно. Если регистрация
привязки не удалась, расширение пишет ошибку в журнал и продолжает работу.

Посмотреть или изменить клавиши отмены, завершения и удаления фразы:

```bash
gsettings --schemadir ~/.local/share/gnome-shell/extensions/gigaam-dictation@aero/schemas \
  get org.gnome.shell.extensions.gigaam-dictation cancel-recording
gsettings --schemadir ~/.local/share/gnome-shell/extensions/gigaam-dictation@aero/schemas \
  set org.gnome.shell.extensions.gigaam-dictation cancel-recording "['<Control>Escape']"
gsettings --schemadir ~/.local/share/gnome-shell/extensions/gigaam-dictation@aero/schemas \
  get org.gnome.shell.extensions.gigaam-dictation finish-recording
gsettings --schemadir ~/.local/share/gnome-shell/extensions/gigaam-dictation@aero/schemas \
  get org.gnome.shell.extensions.gigaam-dictation undo-phrase
```

После смены клавиши перезагрузите расширение или Shell: `Alt+F2` → `r` → `Enter`.

Если копируете расширение вручную, один раз скомпилируйте схему настроек:

```bash
glib-compile-schemas ~/.local/share/gnome-shell/extensions/gigaam-dictation@aero/schemas
```

## Окно настроек

Открыть:

```bash
gnome-extensions prefs gigaam-dictation@aero
```

Страницы:

- «Модель» — модель и устройство;
- «Запись» — микрофон (человеческие названия, полный идентификатор отдельной строкой), максимальная длительность, порог тишины, режим фраз, страховочная пауза, пауза между фразами и порог речи (RMS);
- «Вставка» — режим, сочетание, пауза и пробел;
- «Обратная связь» — уведомления и звуки;
- «Клавиши» — отмена и завершение записи;
- «Плашка» — шрифт, ширина и максимальная высота;
- «Применение» — одна кнопка сохранения настроек демона.

Настройки плашки и клавиш применяются сразу: они хранятся в GSettings расширения.
Настройки модели, записи, вставки и уведомлений сохраняются одной кнопкой
«Сохранить и перезапустить демон» на странице «Применение»: она собирает изменения со всех
страниц и вступает в силу после перезапуска. Если демон остановлен, кнопка запускает его.
Если systemd-юнит не установлен, кнопка всё равно запускает демон через fallback.
Если идёт запись, окно предупредит, что перезапуск её отменит.
При отказе от перезапуска настройки остаются сохранёнными и в окне видно
«Требуется перезапуск демона».

В окне «Клавиши» сочетание задаётся кнопкой «Изменить». Enter и Space можно назначить как
обычные клавиши. Escape назначается кнопкой «Esc» в диалоге; Esc также закрывает диалог без
сохранения. Повтор сочетания между тремя действиями не допускается: при конфликте окно
показывает ошибку. «Сбросить» возвращает defaults: `Escape` для отмены, `Return` для завершения
и `BackSpace` для удаления последней фразы.

Настройки плашки:

| Ключ | По умолчанию | Диапазон |
|---|---|---|
| `plaque-font-size` | 15 pt | 10–36 |
| `plaque-width-percent` | 65% ширины монитора | 30–100 |
| `plaque-max-height-percent` | 28% высоты монитора | 10–80 |

Ширина ограничена полями по 16 px с каждой стороны, всего 32 px. Высота текста автоматическая,
но не больше максимума; длинный текст прокручивается.

## Разработка

- `tests/smoke_test.py` — загрузка модели и распознавание короткого примера; аудио скачивается автоматически.
- `tests/test_config.py` — проверка схемы, типов, диапазонов, атомарной записи и блокировки конфига.
- `tests/test_config_cli.py` — CLI `config` и завершение демона с кодом 2 при неверном конфиге.
- `tests/test_streaming_protocol.py` — протокол состояния, дедупликация слов и отмена на fake stream, без микрофона и без загрузки модели.
- `tests/test_paste.py` — окно-приёмник для проверки вставки: запустить, сфокусировать, затем `gigaam-dictate file <audio-path>`.

## Перенос на другие ОС

Готовые задания для агента на целевой машине:

- [Windows](docs/port-windows.md)
- [macOS](docs/port-macos.md)
