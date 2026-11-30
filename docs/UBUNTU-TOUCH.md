# Голова на Ubuntu Touch — исторические заметки (до 30.11.2026)

> Архив. 30.11.2026 Redmi Note 8 Pro возвращён на стоковый MIUI (см. [RECOVERY.md](RECOVERY.md)), поэтому всё ниже
> описывает прежнюю установку и как есть не воспроизводится. Сохранено как справка по настройке кластера.

## Подключение
- Телефон по USB определяется как RNDIS-адаптер, его адрес: **10.42.0.1** (компьютер: 10.42.0.230).
- SSH принимает **только ключи** (вход по паролю отключён сервером).
- Ключ компьютера: `redmi_key` (публичный — `redmi_key.pub`, метка `chatbox-redmi`),
  уже добавлен в `~/.ssh/authorized_keys` пользователя `phablet` на телефоне.
  В репозиторий ключи не входят — хранятся локально у владельца.

Команда подключения:

    ssh -i <путь>/redmi_key phablet@10.42.0.1

**По Wi-Fi (без USB):** телефон в сети B535_90A3_5G, **статический адрес 192.168.8.123**
(закреплён в NM-профиле B535_90A3_5G: ipv4.method manual, gw/dns 192.168.8.1.
Компьютер тоже в этой сети (192.168.8.194, DHCP).

    ssh -i <путь>/redmi_key phablet@192.168.8.123
    веб-чат LLM: http://192.168.8.123:8080   монитор: http://192.168.8.123:9090

USB-кабель больше не обязателен. SIM Tele2 (LTE) в телефоне активна.

## Устройство
- Ubuntu Touch на базе Ubuntu 24.04.5 LTS, ядро 4.14.141 aarch64, hostname `ubuntu-phablet`.
- Разделы: rootfs 4.3G (свободно ~1G, 78% занято), /home (userdata) 51G (свободно ~48G).
- SSH включён через Developer mode / UT Tweak Tool — после перепрошивки ключ придётся добавить заново.

## Обслуживание (сделано 29.11.2026)
- sudo-пароль phablet задаётся владельцем и в публичной копии скрыт; скрипты ждут его в `SUDO_PASS`.
- rootfs (`/`) — read-only образ системы; писать туда нельзя без `mount -o remount,rw /`, и OTA-обновления сбрасывают такие правки. Зато `/etc/systemd/system`, `/var/log`, `/home` и др. — bind-монты с раздела данных, переживают обновления.
- Журнал systemd ужат до ~46 МБ; лимит 50M задан в `/etc/systemd/journald.conf.d/size-cap.conf` (на rootfs, слетит при OTA) + страховка: таймер `journal-vacuum.timer` (weekly, в `/etc/systemd/system`, переживает OTA).
- Кэши приложений в `~/.cache` почищены (filemanager 78M, openstore 29M).
- Load average ~27 — норма для MTK: потоки ядра в D-state, CPU при этом idle.
- Батарея: износ ~35% (12.6/19.2 Вт·ч). Система: канал 24.04-2.x daily, build 414.

## LLM на телефоне (29.11.2026)
- llama.cpp b12845 (готовые ubuntu-arm64 бинарники): `~/llm/llama-b12845/`, запускать с `LD_LIBRARY_PATH=.`
- Модель: `~/llm/qwen3b.gguf` — Qwen2.5-3B-Instruct Q4_K_M (1.93 ГБ), русский понимает.
- Бенчмарк (pp128/tg32): t2 = 10.4/6.2 t/s (ЛУЧШЕЕ для генерации), t4 = 12.3/5.3, t8 = 16.5/5.3.
  Оптимум: `-t 2` (два больших ядра A76); малые ядра A55 только тормозят генерацию.
- Реальная генерация ~5.7 т/с, температура под нагрузкой 31–32°C — троттлинга нет.
- RPC-бэкенд (libggml-rpc.so) на месте — для кластера: на ноде `rpc-server`, на головной `-rpc ip:port`.
- Флаг `-no-cnv` в новых сборках заменён на `-st` (single-turn).
- Скорость USB scp ~18 МБ/с.
- llama-server: порт 8080, `-t 2 -c 4096`, веб-чат и OpenAI-совместимый API `/v1/chat/completions`.
  АВТОЗАПУСК НАСТРОЕН: systemd-служба `llama-server.service` (Restart=always, Nice=-5),
  управление: `sudo systemctl restart|stop|status llama-server`, лог: `journalctl -u llama-server`.
  Ручной nohup-запуск больше не нужен.
- Мониторинг v2: http://192.168.8.123:9090/ — графики истории за 1 ч (CPU, температура, память, сеть, т/с),
  все термозоны, загрузка 8 ядер + частоты, LLM-статистика (токены, скорость, слоты), сеть Wi-Fi/LTE/USB,
  батарея (Вт, В, мА, циклы, здоровье), диски. Скрипт `~/llm/monitor.py`, JSON API `/api` (включает hist).
  В llama-server.service добавлен флаг `--metrics` (Prometheus /metrics на :8080).
  Батарея: 881 цикл, здоровье 65.5%. Wi-Fi link quality драйвер не отдаёт (всегда 0).
- КЛАСТЕРНЫЙ UI + АВТОПОДКЛЮЧЕНИЕ НОД (monitor v3):
  Головная нода раздаёт: `/join.sh` (установщик, HEAD подставляется), `/monitor.py` (свой код),
  `/head.pub` (ssh-ключ головы, генерируется сам в `~/.ssh/id_ed25519`).
  API: `POST /join` (регистрация, host берётся из адреса запроса), `POST /leave` (удаление).
  Список нод: `~/llm/nodes.json`, перечитывается каждые 5 с без рестарта.
  В UI: чипы нод + таблица «Кластер» (🌡, CPU, RAM, 🔋, LLM, RPC, т/с); клик по ноде — её монитор.

  ПОДКЛЮЧЕНИЕ ЛЮБОГО ТЕЛЕФОНА (одна команда на самом телефоне, в одной Wi-Fi сети с головой):
  - Android (Termux из F-Droid): открыть Termux и выполнить:
      pkg install -y curl && curl -s http://192.168.8.123:9090/join.sh | sh
  - Ubuntu Touch / Droidian / postmarketOS (терминал на телефоне):
      wget -qO- http://192.168.8.123:9090/join.sh | sh
  Скрипт сам: ставит python/openssh (Termux), качает monitor.py, прописывает ssh-ключ головы,
  качает llama.cpp (android-arm64 для Termux / ubuntu-arm64 для Linux), запускает ggml-rpc-server :50100
  и монитор :9090, ставит автозапуск (Termux:Boot-скрипт ~/.termux/boot/redmi-cluster.sh или
  systemd redmi-worker.service при passwordless sudo), регистрирует ноду в UI головы.
  Идемпотентен — повторный запуск обновляет/перезапускает.
  Ограничения: нужен Termux (голый Android без него не годится); 32-bit arm — только монитор;
  для автозапуска на Android нужен Termux:Boot (F-Droid); на Linux без sudo автозапуск вручную.
  Удаление ноды: POST /leave {"host":...} или правка nodes.json.
  КНОПКА «➕ Устройство» в шапке UI:
  - Способ 1 (без команд на телефоне): форма IP/порт/пользователь/пароль → POST /install →
    голова сама ssh-ится на телефон (пароль через SSH_ASKPASS_REQUIRE=force, временный файл,
    удаляется после) и выполняет join.sh. Прогресс: GET /install-status, живой лог в окне.
    На Termux предварительно: passwd (задать пароль) + sshd; порт 8022, пользователь = whoami.
    На UT ssh только по ключам — способ 1 не сработает без заранее добавленного ключа, используй способ 2.
  - Способ 2: QR-код с короткой командой (pkg install -y curl;curl -s http://HEAD:9090/j|sh),
    /j — короткий алиас /join.sh; QR генерируется локально (~/llm/qr.js, qrcode-generator MIT).
  - Защита: ~/llm/HEAD на голове — join.sh на ней ничего не ставит (проверено end-to-end).
  - Пароль в способе 1 идёт по домашней сети открытым http — для домашнего кластера приемлемо.
  RPC-кластер llama.cpp: на голове llama-server --rpc ip1:50100,ip2:50100 (модель только на голове).
  ВКЛЮЧЁН (29.11): в llama-server.service добавлен --rpc 192.168.8.124:50100.
  Загрузка модели по Wi-Fi ~107 с. Распределение проверено: worker rpc-server RSS ~2.0 ГБ,
  head llama-server RSS упал 3853→318 МБ (веса ушли на воркер).
  Скорость в распределённом режиме: ~2.2 т/с (против 6 т/с на одной голове) — плата за Wi-Fi
  round-trip на каждый токен; смысл распределения — модели, не влезающие в один телефон (7B+).
  Откат на одну ноду: убрать --rpc из ExecStart, daemon-reload, restart.
  RPC-ПОРТ 50100 (НЕ 50052!): HyperOS/MIUI блокирует bind на 50052-50053 (EPERM) — проверено strace.
  Бинарник в новых релизах называется ggml-rpc-server (не rpc-server).
  Android-особенности (проверено на Redmi Note 13 / Termux):
  - /proc/stat закрыт SELinux → CPU% берётся из toybox `top -b -n1` (строка «800%cpu … 800%idle»,
    парсить список пар, НЕ dict — ключи-числа дублируются); кэш 10 с.
  - RPC-статус проверять по pid-файлу (os.kill(pid,0)), НЕ TCP-пробой: rpc-server однопоточный
    с backlog=1, пробы забивают очередь и дают ложный down.
  - Перезапуск rpc-server на воркере рвёт связь с головой → после него ОБЯЗАТЕЛЬНО
    systemctl restart llama-server на голове (повторная раздача весов ~107 с).
  - /sys/class/power_supply закрыт → батарея через termux-battery-status (пакет termux-api + приложение Termux:API).
  - Termux sshd принимает ЛЮБОЙ логин (node@/u0_aXXX@) — голова ходит по ключу.
  - strace: только termux-овский ($PREFIX/bin/strace), системный /system/bin/strace не работает.
  - Нода 2: Redmi Note 13 (23124RA7EO), 192.168.8.124, Termux, ssh :8022, rpc :50100, монитор :9090.
  - УПРАВЛЕНИЕ НОДАМИ из UI (кнопки в таблице кластера на голове): ⏸/▶ стоп/старт RPC воркера,
    👑 promote (копирует qwen3b.gguf по scp на воркер, запускает там llama-server :8080,
    старая голова снимает HEAD/останавливает свой llama-server и регистрируется воркером на новой),
    🗑 убрать из кластера. API: POST /node-action {host,action: stop|start|promote|remove},
    прогресс GET /node-action-status. stop ставит ~/llm/disabled на воркере (join.sh/start-worker его уважают).
    start/stop также правят --rpc в llama-server.service головы и рестартуют его (модель ~107 с).
    Для этого на голове sudoers: /etc/sudoers.d/cluster-monitor (NOPASSWD на systemctl llama-server
    и строго заданную sh -c cp tmp-юнита; НА ROOTFS — слетит при OTA, восстановить sudoers.sh).
    На Termux sudo не работает (нет root) — службы воркера управляются по ssh от phablet.
  - НАВИГАЦИЯ: монитор сам определяет роль (~/llm/HEAD есть → head, нет → worker).
    На воркере: кнопка «⬅ Кластер» (адрес из ~/llm/head.url, join.sh его пишет), своя строка
    в таблице вместо чужих нод, скрыты LLM-чат и «➕ Устройство». Имя ноды — getprop ro.product.model.
- Осторожно: `pkill -f llama-server` убивает собственный ssh-shell (совпадение по строке команды); используй `pkill -x` или systemctl.
  АВТОЗАПУСК НАСТРОЕН: служба `redmi-monitor.service` (Restart=always).
  Управление: `sudo systemctl restart|stop redmi-monitor`.

## Заметки
- Если адрес 10.42.0.1 не пингуется: проверить `Get-NetAdapter` (RNDIS-адаптер должен быть Up)
  и `Get-NetIPAddress -AddressFamily IPv4` (адрес компьютера в сети 10.42.0.x).
- Временный сервер раздачи ключа (порт 8000) остановлен, правило фаервола не создавалось
  (node.exe уже разрешён в Windows Firewall).

## Что в репозитории осталось от Ubuntu Touch

Сейчас голова работает в Termux (см. [README](../README.md)), но код для Linux-головы не удалён:

- **`monitor.py` до сих пор умеет systemd-режим.** Если есть `/etc/systemd/system/llama-server.service` и `systemctl`,
  он управляет llama-server через `sudo systemctl` и правит `--rpc` прямо в юните. Иначе работает Termux-режим
  (`~/llm/server.args` и `start-head.sh`).
- `head/systemd/`: `llama-server.service`, `redmi-monitor.service`, `journal-vacuum.{service,timer}`,
  `journald-size-cap.conf`, `sudoers-cluster-monitor` (NOPASSWD для монитора).
- `head/llm/rpc-on.sh` (добавить `--rpc` в юнит) и `sudoers.sh` (вернуть sudoers после OTA). Им нужен sudo-пароль
  в переменной `SUDO_PASS`, в репозитории его нет.
- `head/llm/check-dist.sh`, `load-check.sh`, `worker-mem.sh`, `sudo-check.sh`, `restart-mon.sh`, `set-headurl.sh`:
  диагностика и обслуживание воркера Note 13 (адрес 192.168.8.124 зашит в скрипты).
- `join.sh` по-прежнему ставит воркер и на Linux-телефон (`wget -qO- http://<HEAD>:9090/join.sh | sh`,
  сборка `ubuntu-arm64`, автозапуск через systemd при sudo без пароля).
- `docs/openstore-apps.txt`: список приложений из OpenStore.
- `logs/head/`: бенчмарк и лог llama-server того времени.
