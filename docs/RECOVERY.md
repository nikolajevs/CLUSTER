# Восстановление Redmi Note 8 Pro (begonia) — план и инструменты

Дата: 2026-11-29. Ситуация: после прошивки несовместимого TWRP телефон ушёл в цикл,
затем чёрный экран / нет реакции (вероятно, разряд батареи после циклов).
**Загрузчик (preloader/lk) НЕ прошивался — цел.** Телефон восстанавливаем.

## Что прошито (и что НЕ трогали)
Прошивали: recovery (twrp-a9.img, потом rom-twrp.img), vbmeta (сначала самодельный
vbmeta-disabled.img flags=3, потом rom-vbmeta.img), dtbo (rom-dtbo.img).
НЕ трогали: preloader, lk, lk2, boot, nvram, nvdata, protect1/2, persist, proinfo.

## Активы для восстановления (на ПК, C:\Users\igors\Desktop\redmi)
- `backup-head/partitions/*.img` — дампы nvram(64M), nvdata(64M), nvcfg(32M),
  protect1/2(8M), persist(70M), proinfo(3M). **IMEI и калибровки целы.**
- `rom-*.img` — извлечены из lineage-begonia.zip: boot, dtbo, vbmeta, recovery, twrp.
- В самом `lineage-begonia.zip` есть ВСЕ родные образы: lk.img, preloader_ufs.img,
  md1img, tee, scp, sspm, spmfw, gz, cam_vpu, audio_dsp, logo.bin.
- `unbrick/mtkclient/` — mtkclient V2.1.4 (bkerler), зависимости установлены.
  libusb через `libusb_package` (pip). Запуск: `$env:PYUSB_BACKEND='libusb_package'`.
- `platform-tools/` — adb/fastboot.

## Устройство
- begonia_eea (Европа), MT6785 (Helio G90T), anti=1, unlocked=yes, secure=no.
- Прошивка была Android 10 (QQ3A.200805.001), UT 24.04 поверх Halium 10.
- BROM VID_0E8D PID_0003 (COM3) — компьютер помнит этот режим.

## Путь 1: если появится fastboot
Восстановить родную загрузку образами из ROM (они совместимы между собой):
```
fastboot flash vbmeta rom-vbmeta.img
fastboot flash dtbo rom-dtbo.img
fastboot flash boot rom-boot.img
fastboot flash recovery rom-recovery.img
fastboot reboot
```
Если не грузится — прошить полный комплект firmware из zip (lk, preloader, tee, scp...).
**ВНИМАНИЕ: preloader/lk шить только осознанно — это загрузчик, риск кирпича.**
Но anti=1 и образы из той же ROM (новее текущей A10) → downgrade-кирпича не будет.

## Путь 2: BROM (mtkclient) — если fastboot нет
1. Выключить телефон (Power 30 сек).
2. Зажать ОБЕ громкости (вверх+вниз) и подключить USB к ПК → BROM (VID_0E8D PID_0003).
   Либо: `mtk.py crash` / exploit для MT6785 (без auth, begonia уязвим).
3. Поймать порт: `python mtkclient/mtk.py printkeys` или `mtk.py r recovery recovery.img`.
4. Восстановить разделы: `mtk.py w recovery rom-recovery.img`, `w vbmeta`, `w dtbo`, `w boot`.
5. При потере IMEI: `mtk.py w nvram backup-head/partitions/nvram.img` (и nvdata/nvcfg/protect).
6. Полный сброс к заводскому Android: прошить stock fastboot ROM через mtkclient/SP Flash Tool.

## Драйверы Windows для BROM
Нужен MediaTek VCOM / libusb-win32 драйвер на VID_0E8D&PID_0003.
Если mtkclient не видит — установить через Zadig (libusb-win32) на COM3-устройство.

## Зарядка
После циклов батарея могла сесть в ноль. Зарядка в розетку 30 мин, лампочка моргала
(зарядный контроллер жив). Не трогать кнопки во время зарядки.

## Ключевой вывод
begonia восстанавливается через mtkclient даже из "кирпича" (много случаев на XDA).
Пока цел preloader и есть BROM — телефон не потерян. Главное — зарядить и поймать режим.
