> [!IMPORTANT]
> ### 🚀 Вышла новая улучшенная версия — [**ClearWave**](https://github.com/br3ldDEV/ClearWave)!
>
> **ClearWave** — полностью переписанный на чистом **Rust** наследник этого проекта:
> - ⚡ **Ультранизкая задержка (~20 мс)** и минимальная нагрузка на CPU
> - 🧠 **Встроенный DeepFilterNet3 (AI) + RNNoise (AI) + Spectral** прямо в одном файле
> - 🪟🐧 **Поддержка Windows 10/11 и Linux** (с автосозданием виртуального микрофона в PipeWire / PulseAudio)
> - 📦 **Установка в 1 команду**, встроенные логи и диагностика
>
> 👉 **Перейти к ClearWave: [github.com/br3ldDEV/ClearWave](https://github.com/br3ldDEV/ClearWave)**

# Bzz bzz

Шумоподавление и обработка микрофона в реальном времени для Windows 10/11 (интерфейс в стиле Discord, трей, глобальные хоткеи, RU/EN).

Для передачи очищенного звука в другие программы (Discord, OBS, Telegram, игры) нужен виртуальный аудиокабель — например, [VB-CABLE](https://vb-audio.com/Cable/).

## Скачать / Download

Перейдите в раздел **[Releases](../../releases/latest)** и выберите удобный вариант (Python и консоль не нужны):

- **Установщик (`BzzBzz-Setup.exe`)** — обычная установка с ярлыком, автозапуском и удалением через Windows.
- **Портативная версия (`BzzBzz-Portable-Windows.zip`)** — распакуйте и запустите `BzzBzz.exe`; настройки (`config.json`) хранятся прямо рядом с файлом.

## Возможности / Features
- **Шумоподавление**: `RNNoise` (по умолчанию, ~10 мс), опциональный `DeepFilterNet` и встроенный `Spectral`, плюс регулятор силы подавления (0–100%).
- **Обработка голоса (DSP)**:
  - **High-Pass фильтр** (60–150 Гц) — убирает гул стола и задувание.
  - **Компрессор / AGC** — выравнивает громкость речи.
  - **Noise Gate** — авто (VAD) или ручной порог, настройки Hold / Release, lookahead и мягкий лимитер `tanh`.
- **Удобство**:
  - Пресеты: **Созвоны**, **Игры / Клавиатура**, **Стрим / Подкаст**.
  - Глобальные хоткеи: `Ctrl+Shift+M` (Mute), `Ctrl+Shift+N` (Шумоподавление).
  - Живая иконка пчелы, плавный аудиометр с peak-hold и динамический индикатор в трее.
  - Запись 8 с с прослушиванием **«До / После»** прямо в приложении.
  - Автопереподключение USB-микрофона, проверка наличия VB-CABLE, переключение **RU / EN**.

---

## Для разработчиков / From source

```bat
python -m pip install -r requirements.txt
python bzz.py
```

Опционально — нейросеть DeepFilterNet:
```bat
python -m pip install deepfilternet
```

### Локальная сборка exe / установщика
- `build.bat` собирает `dist\BzzBzz.exe` (и `dist\BzzBzz-Setup.exe`, если установлен Inno Setup).
- В GitHub Actions сборка и публикация релиза запускаются автоматически при пуше тега `v*` (например, `v2.0.0`) или вручную через вкладку **Actions → Build Windows Installer & Portable → Run workflow**.
