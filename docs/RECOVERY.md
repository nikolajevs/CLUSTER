# Восстановление Redmi Note 8 Pro (begonia)

**Итог (30.11.2026):** телефон восстановлен на официальный MIUI 12.5.15 (Android 11, EEA), IMEI и связь
работают, телефон снова голова кластера (Termux, см. [README](../README.md)). Ниже описано, как это было сделано и
что делать, если повторится.

## Устройство

- begonia_eea (Европа), MT6785 (Helio G90T), память UFS, загрузчик разблокирован, anti=1.
- До 29.11 стояла Ubuntu Touch 24.04 поверх Halium 10 (см. [UBUNTU-TOUCH.md](UBUNTU-TOUCH.md)).

## Как было

1. **29.11: кирпич.** После прошивки несовместимого TWRP (recovery, затем vbmeta и dtbo из lineage-begonia.zip)
   телефон ушёл в цикл, потом в чёрный экран.
2. **BROM, загрузочная цепочка.** Через mtkclient (BROM-эксплойт, DA с настройками DRAM из стокового preloader)
   в одной USB-сессии записана стоковая цепочка из официальной прошивки: `lk`, `lk2`, `tee1/2`, `sspm_1/2`,
   `gz1/2`, `scp1/2`, `spmfw` и preloader в `boot1`/`boot2`. Скрипт `unbrick\fix_boot.py` с планом
   `fix_plan.json` до записи сверяет размеры разделов GPT, бэкапит всё, что трогает, и проверяет каждую запись
   чтением. После этого телефон загрузился в fastboot.
3. **Официальная прошивка.** Fastboot-прошивка `begonia_eea_global_images_V12.5.15.0.RGGEUXM_20220826.0000.00_11.0_eea`
   залита её же `flash_all.bat` (`stock\run_flash_all.cmd` подставляет fastboot из `platform-tools`). Данные
   стираются, загрузчик остаётся разблокированным.
4. **IMEI.** Разделы nvram, nvdata, nvcfg, protect1 и protect2 записали из бэкапа `backup-head`, но на MIUI после
   этого падал модем. Причина: бэкап снят под Ubuntu Touch, и в ext4-образах nvdata и protect1 не было
   SELinux-меток. Исправлено так: метки проставлены в копиях образов на ПК, и через BROM записаны только nvdata и
   protect1. Результат: «ALL PARTITIONS WRITTEN AND VERIFIED», IMEI вернулся.

## Если IMEI пропадёт снова

**Никогда не писать сырые `backup-head\partitions\nvdata.img` и `protect1.img`:** в них нет меток, модем упадёт.
Размеченные nvdata и protect1 лежат в `relabel\work\`, писать нужно их.

Если понадобится разметить образы заново:

- Нужен `debugfs` из e2fsprogs (через Cygwin, `C:\cygwin64`) и скрипт `relabel\labels.py`. Без `--apply` он только
  показывает, сколько inode без метки или с чужой меткой.
- Метки взяты из `vendor_file_contexts` стоковой прошивки (`relabel\ctx\`):

  | Образ | Монтируется в | Метка |
  |---|---|---|
  | nvdata | `/mnt/vendor/nvdata` | `u:object_r:nvdata_file:s0` |
  | protect1 | `/mnt/vendor/protect_f` | `u:object_r:protect_f_data_file:s0`, а для `/tee` — `u:object_r:tkcore_protect_data_file:s0` |
  | protect2 | `/mnt/vendor/protect_s` | `u:object_r:protect_s_data_file:s0` |
  | nvcfg | `/mnt/vendor/nvcfg` | `u:object_r:nvcfg_file:s0` |

  ```
  python labels.py work\nvdata.img u:object_r:nvdata_file:s0 --apply
  python labels.py work\protect1.img u:object_r:protect_f_data_file:s0 --tee u:object_r:tkcore_protect_data_file:s0 --apply
  ```

- Запись в BROM: сначала снять текущее состояние (`mtk.py r nvdata now\nvdata.img`, то же для protect1), затем
  `mtk.py w nvdata work\nvdata.img` и `mtk.py w protect1 work\protect1.img`, и проверить запись чтением.

## BROM на этом телефоне

- Телефон выключен, зажать **только Vol+** и вставить USB-кабель. Обе кнопки громкости дают fastboot, а не BROM.
- В диспетчере устройств BROM виден как VID_0E8D PID_0003. Драйвер libusb ставится через Zadig.
- mtkclient на этом ПК чувствителен к порту: если не проходит рукопожатие или auth, нужно попробовать другой
  USB-порт, без хабов.
- Перед запуском mtkclient: `$env:PYUSB_BACKEND='libusb_package'` (libusb из pip-пакета `libusb_package`).

## Что лежит на ПК (`C:\Users\igors\Desktop\redmi`)

| Папка или файл | Что это |
|---|---|
| `stock\` | Официальная fastboot-прошивка V12.5.15.0.RGGEUXM, `run_flash_all.cmd`, логи |
| `unbrick\mtkclient\` | mtkclient (bkerler) с установленными зависимостями |
| `unbrick\fix_boot.py`, `fix_plan.json`, `backup-bootchain\` | Восстановление загрузочной цепочки из BROM и бэкап того, что было до записи |
| `backup-head\partitions\` | Сырые дампы nvram, nvdata, nvcfg, protect1/2, persist, proinfo под Ubuntu Touch. nvdata и protect1 напрямую не писать |
| `relabel\work\` | Копии IMEI-разделов; nvdata и protect1 в них размечены и 30.11 записаны в телефон |
| `relabel\labels.py`, `relabel\ctx\` | Скрипт разметки и `vendor_file_contexts` |
| `now\` | Состояния IMEI-разделов на каждом шаге (до стирания, до записи с метками) и логи |
| `platform-tools\` | adb, fastboot |
| `lineage-begonia.zip`, `rom-*.img`, `twrp-*.img`, `vbmeta-disabled.img` | То, с чего начался кирпич. TWRP-образы не шить |

## Главное

begonia восстанавливается через mtkclient даже из полного кирпича, пока доступен BROM. Загрузочную цепочку и
прошивку можно вернуть из официального fastboot-архива, а IMEI — из `relabel\work\`.
