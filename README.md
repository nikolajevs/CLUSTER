# CLUSTER — LLM-кластер из телефонов на llama.cpp

Распределённый инференс llama.cpp (RPC-бэкенд) на двух телефонах в одной Wi-Fi сети:

| Нода | Устройство | ОС | Адрес | Роли |
|---|---|---|---|---|
| **head** | Redmi Note 8 Pro | Ubuntu Touch (Ubuntu 24.04) | 192.168.8.123 | llama-server :8080 (веб-чат + OpenAI API), монитор/кластерный UI :9090, модель |
| **worker** | Redmi Note 13 (23124RA7EO) | Android / Termux | 192.168.8.124 | ggml-rpc-server :50100 (веса модели), монитор :9090, ssh :8022 |

Модель: Qwen2.5-3B-Instruct Q4_K_M (`qwen3b.gguf`, 1.93 ГБ). В распределённом режиме веса
уходят на воркер по RPC; смысл кластера — модели, не влезающие в один телефон (7B+).

## Содержимое репозитория

```
CLUSTER/
├── README.md                  — вся документация (этот файл)
├── head/                      — голова: Redmi Note 8 Pro, Ubuntu Touch
│   ├── llm/                   — копия ~/llm: скрипты, монитор, qr.js, nodes.json, логи
│   └── systemd/               — юниты systemd, sudoers для монитора, конфиг journald
└── worker/                    — воркер: Redmi Note 13, Termux
    ├── llm/                   — start-worker.sh, head.url, логи, копии отладочных скриптов
    └── termux-boot/           — автозапуск Termux:Boot (redmi-cluster.sh)
```

### Скрипты головы (head/llm)

| Файл | Назначение |
|---|---|
| `monitor.py` | Монитор v3 + кластерный UI :9090: графики истории, батарея, термозоны, LLM-статистика, таблица нод, автоподключение (`/join.sh`, `/j`, `/head.pub`), API `/join`, `/leave`, `/install`, `/node-action` (stop/start/promote/remove). Один код для головы и воркера (роль по файлу `~/llm/HEAD`) |
| `join.sh` | Установщик ноды: ставит python/openssh, качает monitor.py и llama.cpp, прописывает ключ головы, запускает rpc-server и монитор, ставит автозапуск, регистрирует ноду. Идемпотентен |
| `qr.js` | Локальная генерация QR-кода с командой подключения (qrcode-generator, MIT) |
| `nodes.json` | Список нод кластера; монитор перечитывает каждые 5 с без рестарта |
| `rpc-on.sh` | Добавляет `--rpc 192.168.8.124:50100` в llama-server.service и рестартует (нужен `SUDO_PASS`) |
| `sudoers.sh` | Восстанавливает `/etc/sudoers.d/cluster-monitor` после OTA (нужен `SUDO_PASS`) |
| `sudo-check.sh` | Проверка ssh головы на воркер и наличия sudo в Termux |
| `restart-mon.sh` | Копирует monitor.py на воркер и перезапускает его там |
| `set-headurl.sh` | Пишет `~/llm/head.url` на воркере (адрес головы для кнопки «⬅ Кластер») |
| `load-check.sh` | Топ процессов головы по CPU/RAM + top воркера |
| `worker-mem.sh` | Процессы воркера по памяти |
| `check-dist.sh` | Проверка распределения весов: RSS ggml на воркере + журнал головы |
| `bench.log` | Результат llama-bench: t2 = 10.4/6.2 t/s (оптимум), t4, t8 |
| `server.log` | Лог запуска llama-server |

Отладка RPC и портов (использовались и на воркере — копии в `worker/llm`):

| Файл | Назначение |
|---|---|
| `dbg-bind.sh`, `dbg-ports.sh` | Пробы bind портов. Выявлено: HyperOS/MIUI блокирует 50052–50053 (EPERM) → RPC-порт **50100** |
| `dbg-rpc.sh`, `dbg-rpc2.sh`, `dbg-rpc3.sh` | strace bind у ggml-rpc-server (рабочий strace — только termux-овский `$PREFIX/bin/strace`) |
| `dbg-cpu.sh` | CPU в Termux: `/proc/stat` закрыт SELinux → toybox `top -b -n1` |
| `dbg-node.sh` | Диагностика воркера: логи, процессы, парсинг строки top |

Vulkan/GPU-эксперименты (см. раздел ниже):

| Файл | Назначение |
|---|---|
| `build-prep.sh` | Тулчейн (clang/cmake/git) + исходники llama.cpp b12845 в Termux |
| `build-vk.sh` / `build-vk2.sh` / `build-vk3.sh` | Итерации cmake-конфигурации `-DGGML_VULKAN=ON` (зависимости: vulkan-loader, shaderc/glslc, spirv-headers) |
| `build-resume.sh` | Возобновляет сборку после обрыва (`cmake --build build-vk -j4`) |
| `build-err.sh` | Greps ошибок из build-vk.log |
| `gpu-check.sh` / `gpu-check2.sh` / `gpu-check3.sh` | Поиск Vulkan-loader/ICD на Ubuntu Touch и в LXC-контейнере Android |
| `gpu-setup.sh` | Копирует android-сборку llama.cpp + модель в LXC-контейнер головы (нужен `SUDO_PASS`) |
| `gpu-attach.sh` | Проверка Mali/Vulkan внутри LXC (`lxc-attach`, getprop, /dev/mali0) |
| `gpu-bench.sh` | llama-bench `-ngl 99` внутри LXC (нужен `SUDO_PASS`) |

### Воркер (worker/)

| Файл | Назначение |
|---|---|
| `llm/start-worker.sh` | Запуск ggml-rpc-server :50100 и монитора :9090 (pid-файлы, LD_LIBRARY_PATH) |
| `termux-boot/redmi-cluster.sh` | Автозапуск Termux:Boot: wake-lock → sshd → start-worker.sh |
| `llm/head.url` | Адрес головы для навигации «⬅ Кластер» |
| `llm/rpc.log`, `llm/monitor.log` | Логи воркера (снимок на момент экспорта) |
| `llm/build-vk.log` | Лог Vulkan-сборки llama.cpp на воркере (снимок, ~78%) |
| `llm/build-*.sh`, `llm/dbg-*.sh` | Копии скриптов головы, запускались на воркере по ssh |

`monitor.py` на воркере идентичен голове (раздаётся при подключении), поэтому в репозитории один экземпляр — `head/llm/monitor.py`.

### systemd головы (head/systemd)

| Файл | Куда ставится | Заметки |
|---|---|---|
| `llama-server.service` | `/etc/systemd/system/` | `-t 2 -c 4096 --metrics --rpc 192.168.8.124:50100`, Restart=always, Nice=-5. Переживает OTA (bind-монт) |
| `redmi-monitor.service` | `/etc/systemd/system/` | монитор :9090, Restart=always |
| `journal-vacuum.service` + `.timer` | `/etc/systemd/system/` | еженедельный vacuum журнала до 50M, переживает OTA |
| `journald-size-cap.conf` | `/etc/systemd/journald.conf.d/size-cap.conf` | SystemMaxUse=50M; на rootfs — слетит при OTA |
| `sudoers-cluster-monitor` | `/etc/sudoers.d/cluster-monitor` | NOPASSWD для управления llama-server из UI; на rootfs — восстановить `sudoers.sh` после OTA |

## Что НЕ вошло в репозиторий

- **Бинарники llama.cpp b12845** (`~/llm/llama-b12845/`, `~/llm/android/llama-b12845/`) — готовые сборки
  [release b12845](https://github.com/ggml-org/llama.cpp/releases/tag/b12845): `ubuntu-arm64` для головы,
  `android-arm64` для воркера. Запускать с `LD_LIBRARY_PATH=.`. RPC-бинарник в новых релизах называется
  `ggml-rpc-server` (не `rpc-server`).
- **Модель** `qwen3b.gguf` (1.93 ГБ) — Qwen2.5-3B-Instruct Q4_K_M,
  [Qwen/Qwen2.5-3B-Instruct-GGUF](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF).
- **Исходники llama.cpp** на воркере (`~/llm/llama.cpp-b12845/`) — чистый релизный tarball без локальных правок
  (`git status` пуст), качается `build-prep.sh`.
- **SSH-ключи** (`redmi_key` компьютера, `id_ed25519` головы) — приватные ключи не публикуются.
  Ключ головы генерируется сам при первом запуске монитора; публичная часть раздаётся как `/head.pub`.
- **Пароль sudo phablet** — в публичной копии скрыт. Скрипты, которым нужен sudo
  (`gpu-*.sh`, `rpc-on.sh`, `sudoers.sh`), читают его из переменной окружения:
  `export SUDO_PASS='<пароль>'` перед запуском.
- Пустые маркеры `~/llm/HEAD` (роль головы) и `~/llm/disabled` (стоп воркера) — создаются автоматически.

## GPU — итог исследования (29.11.2026): воркер на CPU, GPU — тупик

**РЕШЕНИЕ: воркер Redmi Note 13 работает на CPU (`ggml-rpc-server -t 4`).**
GPU-ускорение на Adreno 610 недостижимо: единственный работающий режим в ~20× медленнее CPU.

### Redmi Note 13 (Snapdragon 685 «bengal», Adreno 610, Android 15, Termux)

Замеры Qwen2.5-3B Q4_K_M (pp64/tg32, т/с):

| Режим | pp64 | tg32 |
|---|---|---|
| **CPU t4 (принят)** | **7.49** | **5.07** |
| CPU t8 | 8.87 | 4.28 |
| GPU OpenCL generic-ядра + clamp + `-fa 0` | 0.39 | 0.25 |

Что выяснено по путям GPU:
- **Доступ к GPU из Termux (рецепт, проверен):** `LD_LIBRARY_PATH=/vendor/lib64` открывает
  vendor-библиотеки (bionic разрешает путь); `libOpenCL.so` есть в `/vendor/etc/public.libraries.txt`.
  Для llama.cpp: скопировать `/vendor/lib64/libOpenCL.so` в каталог сборки (иначе NEEDED берёт
  Termux-заглушку ocl-icd) и запускать с `LD_LIBRARY_PATH=.:$PREFIX/lib:/vendor/lib64`
  (vendor ПОСЛЕДНИМ, иначе ломается libc++_shared). `LD_PRELOAD` vendor-путей запрещён
  namespace «(default)». После этого бэкенд видит `QUALCOMM Adreno(TM) 610 (OpenCL 2.0)`.
- **Vulkan — тупик на уровне драйвера:** Adreno 610 = Vulkan 1.1.128, нет `VK_KHR_16bit_storage`
  (все storage16-фичи = 0), llama.cpp требует его безусловно → `Unsupported device`.
  Детект устройства возможен: системный `/system/lib64/libvulkan.so` (подложить как libvulkan.so.1)
  + ICD-манифест на `/vendor/lib64/hw/vulkan.adreno.so` через `VK_DRIVER_FILES`;
  Termux-овский загрузчик драйвер не находит.
- **OpenCL, Adreno-оптимизированные ядра (по умолчанию):** segfault в компиляторе Qualcomm
  `libllvm-qcom.so → llvm::QGPUI64EmulatePass::emulateModule` (эмуляция 64-бит integer) при
  сборке matmul/flash-attn ядер. Баг закрытого драйвера, не обходится.
- **OpenCL, generic-ядра** (`-DGGML_OPENCL_USE_ADRENO_KERNELS=OFF -DGGML_OPENCL_USE_ADRENO_BIN_KERNELS=OFF
  -DGGML_OPENCL_TARGET_VERSION=200`): ядра компилируются, но крах `clEnqueueNDRangeKernel -54`
  (CL_INVALID_WORK_GROUP_SIZE) + segfault компилятора на flash attention.
- **Рабочий фикс (экспериментальный, в логах воркера):** патч `enqueue_ndrange_kernel` —
  clamp local_work_size под `CL_KERNEL_WORK_GROUP_SIZE` ядра (уменьшать ведущее измерение,
  округлять global) + запуск с `-fa 0`. GPU считает без краха, но 0.25 т/с — generic-ядра
  не оптимизированы под Adreno. Upstream issue [#13115](https://github.com/ggml-org/llama.cpp/issues/13115)
  (закрыт stale, не решён).
- Артефакты на воркере: `~/llm/llama.cpp-b12845/build-cl` (исходник восстановлен из
  `ggml-opencl.cpp.orig`, сборка чистая), логи `~/llm/{clbench*,clgen,nofa*,trace*,clamp*,build-clg}.log`,
  пробы `~/llm/vktest/` (probe.c, clprobe.c, clinit.c, adreno_icd.json). Модель `~/llm/qwen3b.gguf`
  скачана на воркер (2.1 ГБ, с HF). Ключ компьютера chatbox-redmi добавлен в authorized_keys воркера —
  доступ напрямую: `ssh -i redmi_key -p 8022 node@192.168.8.124`.
- `start-worker.sh`: rpc-server зафиксирован с `-t 4` (оптимум SD685: 2×A73+6×A53, t4 лучше t8 по tg).

### Redmi Note 8 Pro (голова, Helio G90T, Mali-G76) — до перепрошивки на Android

- Vulkan — тупик: драйвер Mali r20p0 не экспортирует `vk_icdGetInstanceProcAddr` (проверено grep по
  `/vendor/lib64/egl/libGLES_mali.so`), ни загрузчики, ни ICD-манифесты, ни HAL не дают устройство.
- OpenCL РАБОТАЕТ: `clGetPlatformIDs → platforms=1` через LXC-контейнер Android
  (`lxc-attach`, `LD_LIBRARY_PATH=.:/vendor/lib64`, лоадер `libOpenCL.so.1` подложен в каталог).
  Сборка OpenCL переносилась в `/var/lib/lxc/android/rootfs/data/local/tmp/cl` — эксперимент
  прерван перепрошивкой головы на Android (другой агент). На свежем Android головы путь к
  Mali-G76 OpenCL стоит перепроверить — G76 новее и сильнее Adreno 610.
- Скрипты экспериментов: `head/llm/gpu-*.sh`, `build-cl*.sh`, `cltest.c` (~120 файлов).

---

# Redmi Note 8 Pro — Ubuntu Touch, доступ с этого компьютера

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
  качает llama.cpp (android-arm64 для Termux / ubuntu-arm64 для Linux), запускает rpc-server :50052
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
  - strace: только.termux-овский ($PREFIX/bin/strace), системный /system/bin/strace не работает.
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

## Исследование GPU (2026-11-29, продолжение)

Полные итоги — **[docs/GPU.md](docs/GPU.md)**. Кратко:
- Vulkan на Mali-G76 (драйвер r20p0) — тупик: нет `vk_icdGetInstanceProcAddr`, загрузчик старый HAL.
- **OpenCL-драйвер работает** в Android-контейнере (`clGetPlatformIDs → 1`).
- llama.cpp с GGML_OPENCL собран в Termux; перенос в контейнер блокирует конфликт
  Termux-libc ↔ bionic (`_Unwind_Resume` → segfault). Shim для CL3.0-символов готов (`experiments/cl-shim.c`).
- Рабочие пути: кросс-компиляция с Android NDK на ПК, либо GPU-нода на Android+Termux напрямую (Note 13/Adreno).

Все скрипты экспериментов (120 шт., пароли заменены на `\`) — в **[experiments/](experiments/)**:
`gpu-*` (Vulkan/OpenCL-разведка), `cl-*` (OpenCL-сборка и деплой), `build-*` (сборки llama.cpp),
`dbg-*` (диагностика портов/CPU/RPC), `elf-needed.py` (ELF-парсер), `cltest.c` (проверка OpenCL).

Список совместимых приложений OpenStore (195 шт., игры/медиа) — [docs/openstore-apps.txt](docs/openstore-apps.txt).
