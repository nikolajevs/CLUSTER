# GPU на телефонах кластера — итоги исследования

## Итог (30.11.2026): GPU телефонов не используется

Голова считает только на CPU, а единственный GPU кластера — RTX 3050 на ПК (CUDA rpc-server, см. [README](../README.md)).

| Телефон | GPU | Что проверено | Вывод |
|---|---|---|---|
| Redmi Note 8 Pro (голова), стоковый MIUI, Android 11 | Mali-G76 MC4, драйвер r26p0 | Vulkan; OpenCL с vendor-библиотеками, скопированными в `~/llm/gpu/mali` | **Тупик.** Vulkan только 1.1, а llama.cpp нужен 1.2. OpenCL 2.1 работает, но OpenCL-бэкенд llama.cpp b12845 принимает только Adreno и Intel (у Mali subgroup 8) |
| Redmi Note 8 Pro под Ubuntu Touch (до 29.11) | Mali-G76, драйвер r20p0 | Всё, что описано ниже | **Тупик.** Vulkan без ICD-интерфейса, OpenCL упёрся в Termux-libc ↔ bionic |
| Redmi Note 13 (из кластера убран) | Adreno 610 | Vulkan, OpenCL | **Тупик.** Vulkan 1.1 без `VK_KHR_16bit_storage`; OpenCL-ядра Adreno роняют компилятор, generic-ядра в ~20 раз медленнее CPU |

Без нового подхода (другой драйвер или другой бэкенд) пробовать снова не стоит.

Замер на Redmi Note 13 (Adreno 610), Qwen2.5-3B Q4_K_M, т/с:

| Режим | pp64 | tg32 |
|---|---|---|
| **CPU `-t 4` (был принят для воркера)** | **7.49** | **5.07** |
| CPU `-t 8` | 8.87 | 4.28 |
| GPU OpenCL generic + clamp + `-fa 0` | 0.39 | 0.25 |

---

# Архив: Mali-G76 под Ubuntu Touch (29.11.2026)

Статус на тот момент: OpenCL-драйвер работал, llama.cpp на GPU не запустился (несовместимость libc). Все скрипты
экспериментов лежат в `experiments/`.

## Железо и доступ
- GPU: ARM Mali-G76 MC4 (Bifrost), драйвер `libGLES_mali.so` версии **r20p0** (Android 9/10 эпоха).
- Устройство `/dev/mali0` существует и доступно (crw-rw-rw-), пользователь phablet в группах `video`, `android_graphics`.
- Драйверы лежат в Android-разделе, видимом из UT как `/var/lib/lxc/android/rootfs/vendor/lib64/`:
  - `egl/libGLES_mali.so` (42 МБ — GLES + Vulkan + OpenCL в одном),
  - `libOpenCL.so` (ICD-загрузчик),
  - `hw/vulkan.mt6785.so` → симлинк на `egl/libGLES_mali.so`.

## Путь 1: напрямую из Ubuntu Touch — НЕ РАБОТАЕТ
- Системный `libOpenCL.so.1` ( Mesa/ Clover-заглушка): `clGetPlatformIDs → -1001 (no platforms)`.
- Vulkan-загрузчик UT (1.2.183) не видит Android-драйвер: разные libc (glibc vs bionic), hybris-прослойка покрывает только EGL/GLES для UI, не compute.

## Путь 2: Android-контейнер (LXC `android`) — частичный успех
В UT работает полноценный Android-контейнер: `sudo lxc-attach -n android -- /system/bin/sh -c '...'`.
Внутри — родной bionic-линкер, `/dev/mali0`, все vendor-библиотеки. Готовые Android-бинарники
llama.cpp (релиз b12845, `llama-*-bin-android-arm64.tar.gz`) там запускаются (CPU-инференс проверен:
pp64 26 т/с, tg32 5.6 т/с на 8 потоках).

### Vulkan — ТУПИК (проверено исчерпывающе)
- Драйвер r20p0 экспортирует только `vkCreateInstance/vkGetInstanceProcAddr/...`,
  **НЕТ `vk_icdGetInstanceProcAddr`** — современный ICD-интерфейс отсутствует.
- Системный Android-загрузчик (`/system/lib64/libvulkan.so`) — старый HAL-загрузчик
  (`hw_get_module` + `ro.hardware.vulkan`), не понимает `VK_ICD_FILENAMES`, ICD-манифесты,
  и требует Vulkan 1.2 при HAL-драйвере 1.1.
- Пробовано: Termux-загрузчик (KHronos loader) + ICD json (разные api_version),
  `/data/local/debug/vulkan/libvulkan.so`, HAL как libvulkan.so.1, props
  `ro.hardware.vulkan=mt6785`, `vulkan.enable=1`, ICD в `/vendor/etc/vulkan/icd.d` (remount rw внутри контейнера).
  Везде: `ggml_vulkan: Error: Vulkan 1.2 required` / no devices.
- Вывод: без нового драйвера Mali (r30+) Vulkan на этом устройстве не поднять.

### OpenCL — ДРАЙВЕР РАБОТАЕТ ✅
Ключевой эксперимент (`experiments/cltest.c`, собран в Termux clang):
```
# внутри контейнера, БЕЗ LD_PRELOAD:
LD_LIBRARY_PATH=.:/vendor/lib64 ./cltest
clGetPlatformIDs ret=0 platforms=1
```
- Драйвер заявляет OpenCL 2.0/2.1 (строки в libGLES_mali.so), экспортирует 1620 символов.
- llama.cpp имеет OpenCL-бэкенд (`GGML_OPENCL=ON`), оптимизированный под Mali/Adreno.

### Сборка llama.cpp с OpenCL (на воркере, Termux clang 21)
```
pkg install clang cmake git shaderc spirv-headers opencl-headers ocl-icd
cmake -B build-cl -DGGML_OPENCL=ON -DGGML_VULKAN=OFF -DGGML_NATIVE=OFF \
  -DGGML_OPENMP=OFF -DLLAMA_CURL=OFF -DCMAKE_BUILD_TYPE=Release \
  -DOpenCL_INCLUDE_DIR=$PREFIX/include -DOpenCL_LIBRARY=$PREFIX/lib/libOpenCL.so
cmake --build build-cl -j4 --target llama-bench llama-cli llama-server
```
Сборка успешна (`libggml-opencl.so`).

### Блокер: несовместимость Termux-libc ↔ Android-bionic
Перенос сборки в контейнер головы упирается в две проблемы:
1. **Недостающие символы OpenCL 3.0**: из 35 требуемых `cl*` функций драйверу не хватает
   только `clCreateBufferWithProperties` (CL3.0) и `clGetKernelSubGroupInfo` (есть только KHR-имя
   в ICD-загрузчике). Решено shim-библиотекой `experiments/cl-shim.c`:
   - `clCreateBufferWithProperties(props=NULL)` → `clCreateBuffer`;
   - `clGetKernelSubGroupInfo` → `clGetKernelSubGroupInfoKHR`.
2. **`_Unwind_Resume` (раскрутка стека)**: Termux-сборка линкуется с `libandroid-support.so`
   (собственная libc-обёртка Termux), которая экспортирует `_Unwind_Resume`, но её подгрузка
   в bionic-процесс через LD_PRELOAD даёт **segfault** (конфликт аллокаторов/TLS с bionic).
   Без неё — `cannot locate symbol _Unwind_Resume`.
   Пробовано: LD_PRELOAD, patchelf --add-needed (патчить пришлось на воркере — сам patchelf
   в контейнере не линкуется), статический libunwind.a (пустой, символов нет),
   `-fno-exceptions -fno-unwind-tables` (llama.cpp не собирается без исключений),
   libandroid-glob вместо support (тот же segfault).

### Пути решения (не пробованы)
1. **Кросс-компиляция с Android NDK на ПК** (Windows/Linux): NDK clang собирает под чистый
   bionic, `_Unwind_Resume` встроен в libc++_static NDK. Единственный заведомо рабочий путь.
   ~1 ГБ NDK, cmake toolchain-файл NDK, `-DGGML_OPENCL=ON`, линковка с vendor libOpenCL.so.
2. **GPU-нода на Android+Termux напрямую** (Note 13, Adreno): без контейнера, Termux-сборка
   работает нативно. Драйвер Adreno новее (OpenCL 3.0), shim не нужен. Проще всего.
3. Новый драйвер Mali (пантфрост/mainline) — не для этого ядра 4.14.

## Прочие находки
- `strace` в контейнере: системный `/system/bin/strace` есть; в Termux — только `$PREFIX/bin/strace`.
- Свой ELF-парсер `experiments/elf-needed.py` (readelf в контейнере нет) — читает DT_NEEDED/SONAME.
- logcat из контейнера: `logcat -d` работает; драйвер Mali пишет `E mali` при инициализации EGL.
- Контейнерный `/vendor` remount,rw работает ТОЛЬКО изнутри `lxc-attach` (снаружи rootfs ro).
- Vulkan-сборка llama.cpp тоже сделана (`experiments/build-vk*.sh`, воркер, ~35 мин) —
  пригодится для GPU-ноды на Android с новым драйвером (Adreno Note 13 поддерживает Vulkan 1.3).

## Скорости для сравнения (Qwen2.5-3B Q4_K_M)
| Конфигурация | pp | tg |
|---|---|---|
| head CPU 2×A76 (UT) | 10.4 т/с | 6.2 т/с |
| head CPU 8 потоков (UT) | 16.5 | 5.3 |
| head CPU 8 потоков (Android-контейнер) | 26.0 (pp64) | 5.6 |
| кластер head+worker по Wi-Fi RPC | 6.8 | 2.2 |
| GPU Mali-G76 (ожидание, OpenCL) | ? | ~8–15 т/с (оценка) |
