# CLUSTER — LLM-кластер из телефонов на llama.cpp

Распределённый инференс llama.cpp (RPC-бэкенд) на телефонах в одной Wi-Fi сети. Голова держит
модель и llama-server, воркеры отдают свою память через `ggml-rpc-server`. Смысл кластера —
модели, не влезающие в один телефон (7B+).

## Текущий статус (30.11.2026)

| Нода | Устройство | Состояние | Адрес | Роли |
|---|---|---|---|---|
| **head** | Redmi Note 8 Pro (Helio G90T) | **Возвращён на стоковый MIUI** после неудачной прошивки TWRP ([docs/RECOVERY.md](docs/RECOVERY.md)). Ubuntu Touch и вся настройка головы утрачены, нужно поднимать заново | 192.168.8.123 (был) | llama-server :8080, монитор/кластерный UI :9090 |
| **worker** | Redmi Note 13 (23124RA7EO, SD685) | Работает в Termux, `ggml-rpc-server -t 4` на CPU | 192.168.8.124 | ggml-rpc-server **:50100**, монитор :9090, ssh :8022 |

- Модель: Qwen2.5-3B-Instruct Q4_K_M (`qwen3b.gguf`, 1.93 ГБ).
- Последний рабочий замер кластера (голова на Ubuntu Touch): одна голова ~6 т/с, голова + воркер по
  RPC ~2.2 т/с (Wi-Fi round-trip на каждый токен), загрузка весов на воркер ~107 с.
- GPU — тупик на обоих телефонах, воркер на CPU (итоги ниже и в [docs/GPU.md](docs/GPU.md)).
- Следующий шаг: решить, чем будет голова на MIUI (Termux, как воркер), и переподнять llama-server.

## Структура репозитория

```
CLUSTER/
├── head/
│   ├── llm/          — monitor.py, join.sh, qr.js, nodes.json, служебные скрипты головы
│   ├── systemd/      — юниты systemd, sudoers для монитора, конфиг journald (для Linux-головы)
│   └── termux-boot/  — автозапуск головы в Termux (redmi-head.sh)
├── pc/              — monitor-pc.py (агент монитора + управление ролями ПК), cluster-pc.ps1, cluster-pc-loop.cmd
├── worker/
│   ├── llm/          — start-worker.sh, head.url
│   └── termux-boot/  — автозапуск Termux:Boot (redmi-cluster.sh)
├── logs/             — снимки логов на момент экспорта (head: bench/server, worker: rpc/monitor/build-vk)
├── experiments/      — все одноразовые скрипты экспериментов (gpu-*, cl-*, build-*, dbg-*), ~120 шт.
└── docs/             — GPU.md, RECOVERY.md, UBUNTU-TOUCH.md (архив настройки головы), openstore-apps.txt
```

### head/llm

| Файл | Назначение |
|---|---|
| `monitor.py` | Монитор + кластерный UI :9090: графики, батарея, термозоны, LLM-статистика, таблица нод, автоподключение (`/join.sh`, `/j`, `/head.pub`), API `/join`, `/leave`, `/install`, `/node-action` (stop/start/promote/remove). Один код для головы и воркера (роль по файлу `~/llm/HEAD`) |
| `start-head.sh` | Голова в Termux (MIUI): запускает llama-server с аргументами из `~/llm/server.args` (pid в `server.pid`) и монитор; `start-head.sh server` — перезапуск только llama-server |
| `join.sh` | Установщик ноды: python/openssh, monitor.py, llama.cpp, ключ головы, rpc-server :50100 и монитор, автозапуск, регистрация. Идемпотентен |
| `qr.js` | Локальная генерация QR-кода с командой подключения (qrcode-generator, MIT) |
| `nodes.json` | Список нод; монитор перечитывает каждые 5 с |
| `rpc-on.sh` | (Linux-голова) Добавляет `--rpc 192.168.8.124:50100` в llama-server.service (нужен `SUDO_PASS`) |
| `sudoers.sh` | Восстанавливает `/etc/sudoers.d/cluster-monitor` после OTA (нужен `SUDO_PASS`) |
| `restart-mon.sh`, `set-headurl.sh` | Обновить монитор / адрес головы на воркере |
| `check-dist.sh`, `load-check.sh`, `worker-mem.sh`, `sudo-check.sh` | Диагностика: распределение весов, нагрузка, память воркера, ssh/sudo |

### worker

| Файл | Назначение |
|---|---|
| `llm/start-worker.sh` | Запуск ggml-rpc-server :50100 (`-t 4`) и монитора :9090 (pid-файлы, LD_LIBRARY_PATH) |
| `llm/head.url` | Адрес головы для кнопки «⬅ Кластер» |
| `termux-boot/redmi-cluster.sh` | Termux:Boot: wake-lock → sshd → start-worker.sh |

`monitor.py` на воркере идентичен голове (раздаётся при подключении), поэтому в репозитории один экземпляр.

## Голова в Termux (стоковый MIUI)

Монитор сам определяет режим головы: если есть `/etc/systemd/system/llama-server.service` и
`systemctl` — управляет через systemd (как раньше на Ubuntu Touch), иначе — Termux-режим:

- llama-server запускается в цикле перезапуска (каждые 10 с): если голова загрузилась раньше ПК/воркеров и
  `--rpc` ещё недоступен, сервер сам поднимется, когда они появятся; лог в `~/llm/server.log`;
- аргументы llama-server лежат в `~/llm/server.args` (одна строка, `$HOME` раскрывается). Модель, `-t`,
  `-c`, `-ngl` правятся там руками; кнопки монитора меняют только список `--rpc`;
- ▶/⏸ у воркера в UI: запуск/остановка его rpc-server + добавление/удаление его адреса из `--rpc` и
  перезапуск llama-server на голове через `start-head.sh server`; 👑 работает так же через `start-head.sh`.

Установка (Termux из F-Droid + Termux:Boot):

```sh
pkg install -y python openssh
mkdir -p ~/llm ~/.termux/boot
# llama.cpp b12845 android-arm64 → ~/llm/llama-b12845/, модель → ~/llm/qwen3b.gguf
# из репозитория: head/llm/{monitor.py,start-head.sh,join.sh,qr.js,nodes.json} → ~/llm/
#                 head/termux-boot/redmi-head.sh → ~/.termux/boot/ (chmod +x)
sh ~/llm/start-head.sh      # llama-server :8080 + монитор :9090
```

## ПК в мониторе

На ПК (Windows, без админа, порт закрыт для LAN) работает `pc/monitor-pc.py`: только stdlib, слушает
`127.0.0.1:9090`, отдаёт `/api` в формате монитора (CPU, RAM, GPU через `nvidia-smi`, батарея, сеть,
Wi-Fi, процессы, число `ggml-rpc-server`). Голова читает его через ещё один обратный туннель
(`ssh ... -R 127.0.0.1:9091:127.0.0.1:9090`), а в `~/llm/nodes.json` головы стоит нода
`{"host": "127.0.0.1", "port": 9091, "kind": "pc"}`. Для такой ноды кнопки ▶/⏸/👑 скрыты, в таблице
есть колонка GPU.

CPU на Android 10+: `/proc/stat` закрыт, поэтому загрузка ядер считается по `cpuidle/state*/time`
(время простоя ядра из sysfs). Сеть на голове MIUI: `/proc/net/dev` и `/sys/class/net` закрыты; остаётся
`ip -s link` (`pkg install iproute2`).

## Роли кластера (кто голова, кто воркер)

В dashboard головы есть панель «🎛 Роли кластера»: голова (где работает llama-server) — телефон или ПК,
воркеры — CUDA/CPU rpc-server на ПК или rpc-server на телефоне (:50100), плюс `-ngl`, `-ts`, `-c`, `-t`
и готовые пресеты. «Применить» сохраняет `~/llm/cluster.json` и перестраивает кластер:

- **голова — телефон**: `server.args` собирается заново, ПК включает/выключает роли `rpc-cuda`/`rpc-cpu`;
- **голова — ПК**: на телефоне создаётся `~/llm/llm.off` (start-head.sh не поднимает llama-server),
  ПК запускает `llama-win-cuda\llama-server.exe` с аргументами из `llm.args` (роль `llm`), телефон по
  желанию даёт rpc-server :50100, а монитор телефона пробрасывает `:8080` → туннель `127.0.0.1:8081` на
  ПК — адрес чата не меняется.

ПК управляется через туннель монитора (`POST /roles` у `monitor-pc.py`): роли в `cluster-pc-loop.cmd`
пропускаются, пока есть `roles\<роль>.off`, а llama-server запускается только при `roles\llm.on`.
Скрипты ПК лежат в `pc/` (`cluster-pc.ps1`, `cluster-pc-loop.cmd`).

Сторож: раз в 2 мин, когда llama-server свободен, монитор головы просит у него 1 токен; два отказа подряд
(например, умер RPC-туннель, а `/health` всё ещё 200) → перезапуск llama-server. На Termux-голове в
`$PREFIX/etc/ssh/sshd_config` стоит `ClientAliveInterval 15` и `ClientAliveCountMax 4`, чтобы зависшие
туннельные сессии освобождали порты примерно за минуту.

## Связь голова ↔ ПК: USB и Wi-Fi

Основной канал — USB (adb reverse), запасной — ssh-туннели по Wi-Fi. На qwen7b USB быстрее примерно в 1,5 раза (tg 8.7 против 5.7 т/с, пинг ~8 мс против ~20 мс).

| что | USB (роль `usb`, adb reverse) | Wi-Fi (роли `tun-*`, ssh -R) |
|---|---|---|
| rpc-server CUDA | 127.0.0.1:50120 | 127.0.0.1:50111 |
| rpc-server CPU | 127.0.0.1:50121 | 127.0.0.1:50110 |
| агент ПК (monitor-pc.py) | 127.0.0.1:9092 | 127.0.0.1:9091 |

- В `~/llm/server.args` пишутся Wi-Fi-порты. Перед каждым (пере)запуском llama-server `start-head.sh` выбирает канал и пишет выбор в `~/llm/rpc.active`. В режиме `auto` USB берётся, только если:
  1. агент ПК отвечает на `/ping` через :9092 (простой TCP-коннект к :50120 не годится: после обрыва adb на телефоне остаётся висячий listener adbd);
  2. кэш весов на ПК тёплый (`~/llm/rpc.warm` совпадает с моделью, -ngl, -ts и набором воркеров). Холодная загрузка гонит гигабайты весов и уже трижды роняла adb посреди заливки, поэтому она всегда идёт по Wi-Fi.
- `~/llm/rpc.warm` пишет монитор, когда модель полностью загрузилась; стирает, если агент ПК видит пустой кэш rpc-server (`%LOCALAPPDATA%\llama.cpp\rpc`).
- Монитор каждые 5 с пингует агент ПК через оба канала. Если llama-server работает по USB, USB пропал на 15 с, а Wi-Fi жив — llama-server сразу перезапускается и уходит на Wi-Fi. Обратно на USB монитор переходит сам: модель загружена по Wi-Fi, кэш тёплый, USB стабилен 2 мин, 2 мин нет генерации и с последнего перезапуска прошло 10 мин. Сразу — кнопкой «На USB сейчас» в карточке «Связь с ПК».
- Роль `usb` на ПК (`cluster-pc-loop.cmd usb`) каждые 10 с проверяет телефон в adb и восстанавливает reverse-порты; `roles\usb.off` её выключает, лог — `cluster-logs\usb.log`.
- После замены `cluster-pc-loop.cmd` нужно `cluster-pc.ps1 -Stop` и запуск заново: cmd дочитывает батник по смещению, и правка под работающими циклами их ломает.

### Если Termux перезапустился без перезагрузки телефона

Termux:Boot срабатывает только при загрузке. Поэтому:
- `head/llm/ensure-head.sh` запускает то, что не работает (sshd, монитор, цикл llama-server), и не трогает работающее. Подключается одной строкой в `~/.bashrc` на телефоне:
  `[ -f ~/llm/ensure-head.sh ] && (sh ~/llm/ensure-head.sh >/dev/null 2>&1 &)`
- Роль `usb` на ПК раз в ~60 с проверяет `adb shell pidof com.termux` и, если Termux не запущен, открывает его (`am start`). Новая сессия Termux выполняет `.bashrc`, и голова поднимается сама.
- Монитор раз в минуту проверяет sshd и запускает его, если он упал (на нём держатся Wi-Fi-туннели).

## Подключение ноды

На телефоне в той же Wi-Fi сети, что и голова:

```sh
# Android (Termux из F-Droid)
pkg install -y curl && curl -s http://<HEAD>:9090/join.sh | sh
# Linux-телефон (Ubuntu Touch / Droidian / postmarketOS)
wget -qO- http://<HEAD>:9090/join.sh | sh
```

Либо кнопка «➕ Устройство» в UI головы: по ssh-паролю или QR-кодом. На голове
`llama-server ... --rpc ip1:50100,ip2:50100`. Откат на одну ноду: убрать `--rpc`, перезапустить llama-server.

## Важные грабли

- **RPC-порт 50100, не 50052**: HyperOS/MIUI блокирует bind на 50052–50053 (EPERM, проверено strace).
- Бинарник RPC в новых релизах называется `ggml-rpc-server` (не `rpc-server`); запускать с `LD_LIBRARY_PATH=.`.
- Перезапуск rpc-server на воркере рвёт связь → обязательно перезапустить llama-server на голове (~107 с).
- RPC-статус проверять по pid-файлу, не TCP-пробой: rpc-server однопоточный с backlog=1.
- MIUI/Android 11 в Termux закрывает `/proc/stat`, `/proc/loadavg`, `/proc/uptime`, `/proc/net/dev`,
  `/sys/class/thermal`. Монитор берёт uptime и load из `sysinfo()`, вместо загрузки CPU показывает частоты ядер,
  сеть из `/sys/class/net/*/statistics` (или `ip -s link`, `pkg install iproute2`). Батарея, её температура и
  сигнал Wi-Fi только через **Termux:API**: приложение из того же источника, что и Termux (GitHub-сборка к
  GitHub-сборке, иначе не совпадут подписи) + `pkg install termux-api`.
- Termux: `/proc/stat` закрыт SELinux → CPU из toybox `top -b -n1`; батарея через `termux-battery-status`;
  рабочий strace только `$PREFIX/bin/strace`; sshd принимает любой логин.
- `pkill -f llama-server` убивает собственный ssh-shell — используй `pkill -x` или systemctl.
- Оптимум потоков: голова G90T `-t 2` (два A76), воркер SD685 `-t 4`.

## Что НЕ вошло в репозиторий

- **Бинарники llama.cpp b12845** — [release b12845](https://github.com/ggml-org/llama.cpp/releases/tag/b12845):
  `ubuntu-arm64` для Linux-головы, `android-arm64` для Termux.
- **Модель** `qwen3b.gguf` — [Qwen/Qwen2.5-3B-Instruct-GGUF](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF).
- **SSH-ключи** и **sudo-пароль**. Скрипты, которым нужен sudo, читают его из `SUDO_PASS`.
- Маркеры `~/llm/HEAD` (роль головы) и `~/llm/disabled` (стоп воркера) создаются автоматически.

## GPU — итог: тупик, воркер на CPU

Redmi Note 13 (Adreno 610), Qwen2.5-3B Q4_K_M, т/с:

| Режим | pp64 | tg32 |
|---|---|---|
| **CPU t4 (принят)** | **7.49** | **5.07** |
| CPU t8 | 8.87 | 4.28 |
| GPU OpenCL generic + clamp + `-fa 0` | 0.39 | 0.25 |

- Adreno 610: Vulkan 1.1 без `VK_KHR_16bit_storage` (llama.cpp требует); OpenCL Adreno-ядра роняют
  компилятор Qualcomm; generic-ядра работают только с патчем и в ~20× медленнее CPU.
- Mali-G76 (голова): Vulkan-драйвер не экспортирует ICD; OpenCL работал в LXC Ubuntu Touch, но
  запуск llama.cpp упёрся в Termux-libc ↔ bionic. На стоковом MIUI путь стоит перепроверить.

Подробности и рецепты — [docs/GPU.md](docs/GPU.md); заметки по прежней Ubuntu Touch-голове —
[docs/UBUNTU-TOUCH.md](docs/UBUNTU-TOUCH.md).
