# SteamBooster Linux

Неофициальный Linux-хост для [SteamBooster](https://steambalance.cc/booster) (SteamBalance).

Официальный инжектор — Windows-only (`steambooster.exe`). Этот проект поднимает совместимый CDP-хост на Linux: внедряет открытый `booster-framework` и плагины в Steam через Chrome DevTools Protocol.

**Это не продукт SteamBalance.** Нет гарантии полного паритета с Windows `.exe`.

Открытый JS (MIT):  
[STEAMBALANCE/booster-framework](https://github.com/STEAMBALANCE/booster-framework) · [STEAMBALANCE/booster-plugins](https://github.com/STEAMBALANCE/booster-plugins)

---

## Что работает

- Кнопка **Пополнить** и popup checkout в шапке Steam  
- Page-mods Store (addfunds / каталог-кнопка в nav)  
- **Каталог игр** на `steambalance.cc` через мост `window.SteamBooster`  
- Native bridge: `net_fetch`, configs, bus, store country, purchaseKey  

Может отличаться от Windows: часть native-only фич, автообновление манифеста, точное поведение shell.

---

## Требования

- Linux x86_64  
- Установленный **Steam** (нативный пакет предпочтительнее Flatpak)  
- **Python 3.10+** с модулем `venv`  
- Доступ к `http://127.0.0.1:8080` (CDP Steam CEF)  

### Пакеты по дистрибутивам

**Arch / EndeavourOS / Manjaro**

```bash
sudo pacman -S steam python python-pip
```

**Debian / Ubuntu / Linux Mint**

```bash
sudo apt update
sudo apt install steam-installer python3 python3-venv python3-pip
# либо: steam-devices + steam из репозитория Valve
```

**Fedora**

```bash
sudo dnf install steam python3 python3-pip
```

**openSUSE**

```bash
sudo zypper install steam python3 python3-pip python3-venv
```

Steam из Flatpak обычно тоже можно, но пути CEF-маркеров другие — см. [Flatpak](#flatpak-steam).

---

## Установка

```bash
git clone https://github.com/NodalHGK/steambooster-linux.git
cd steambooster-linux
chmod +x install.sh scripts/steambooster
./install.sh
```


Скрипт положит файлы в `~/.local/share/steambooster`, создаст venv, поставит `requests` / `websockets`, установит лаунчер в `~/.local/bin/steambooster` и создаст маркеры:

- `~/.local/share/Steam/.cef-enable-remote-debugging`
- `~/.steam/steam/.cef-enable-remote-debugging`

Убедись, что `~/.local/bin` в `PATH`:

```bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc   # или ~/.zshrc / config.fish
```

---

## Запуск

1. Полностью закрой Steam (`killall steam` при необходимости).  
2. Запусти хост:

```bash
steambooster
```

3. Хост сам стартует Steam с CEF debugging, если CDP ещё не поднят. Лог:

```bash
tail -f ~/.local/share/steambooster/host.log
```

Ожидай строки вроде `✔ CDP`, `✔ injected shared/main/web`.

4. В клиенте Steam должны появиться кнопки Booster.

Остановка хоста:

```bash
pkill -f "$HOME/.local/share/steambooster/host.py"
```

---

## Flatpak Steam

Если Steam установлен как Flatpak:

1. Включи remote debugging для CEF внутри sandbox (зависит от сборки; часто помогает запуск с `--env=...` или override).  
2. Проброс порта CDP, например:

```bash
flatpak override --user com.valvesoftware.Steam --share=network
```

3. Маркер CEF может лежать в  
`~/.var/app/com.valvesoftware.Steam/data/Steam/.cef-enable-remote-debugging` — создай пустой файл вручную.  
4. Проверь `curl -s http://127.0.0.1:8080/json | head`.

Нативный Steam проще для этого хоста.

---

## Обновление

```bash
cd steambooster-linux
git pull
./install.sh
pkill -f "$HOME/.local/share/steambooster/host.py" || true
steambooster
```

---

## Удаление

```bash
pkill -f "$HOME/.local/share/steambooster/host.py" || true
rm -f ~/.local/bin/steambooster
rm -rf ~/.local/share/steambooster
# маркеры CEF можно оставить или удалить:
# rm -f ~/.local/share/Steam/.cef-enable-remote-debugging ~/.steam/steam/.cef-enable-remote-debugging
```

---

## Устройство

| Контекст Steam | Что инжектится |
|----------------|----------------|
| `SharedJSContext` | framework, `contextKind=shared` (relay) |
| `Steam` / SP Desktop | framework + checkout + rateaccount (+ addfunds main) |
| store / community / help | framework + addfunds |
| `steambalance.cc` | мост `window.SteamBooster` (каталог) |

Bridge: `Runtime.addBinding('__sb_native')` → Python → `window.__sb_resolve`.

Версии бандлов в этом релизе: framework `1.0.4`, checkout `1.0.9`, addfunds `1.0.10`, rateaccount `1.0.6`.

---

## Troubleshooting

| Симптом | Что сделать |
|---------|-------------|
| Нет CDP на `:8080` | Закрой Steam, снова `steambooster`; проверь маркеры `.cef-enable-remote-debugging` |
| Нет кнопок | Смотри `host.log` на `injected main`; не подключай лишний DevTools к тем же target’ам |
| Каталог: `tickets_count` | Нужен хост ≥ `1.0.4-linux-host.8` с front-мостом; переустанови и перезапусти |
| `bus.publish` warnings | Часто безвредны при старте до подписки плагинов |
| Flatpak | См. раздел выше; предпочти нативный Steam |

Проверка CDP вручную:

```bash
curl -s http://127.0.0.1:8080/json | python3 -m json.tool | head
```

---

## Лицензия

Код хоста — MIT (см. `LICENSE`).  
Банды JS — MIT, © SteamBalance (upstream).

Steam и SteamBooster — товарные знаки соответствующих владельцев. Этот репозиторий не аффилирован с Valve или SteamBalance.
