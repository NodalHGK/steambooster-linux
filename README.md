# SteamBooster Linux

Неофициальный Linux-хост для [SteamBooster](https://steambalance.cc/booster) (SteamBalance).

Официальный инжектор — Windows-only (`steambooster.exe`). Этот проект поднимает совместимый CDP-хост на Linux: внедряет открытый `booster-framework` и плагины в Steam через Chrome DevTools Protocol.

**Это не продукт SteamBalance.** Нет гарантии полного паритета с Windows `.exe`.

Открытый JS (MIT):  
[STEAMBALANCE/booster-framework](https://github.com/STEAMBALANCE/booster-framework) · [STEAMBALANCE/booster-plugins](https://github.com/STEAMBALANCE/booster-plugins)

### Что нового

- «Выйти» в трее убирает Booster из открытого Steam; «Каталог игр» в магазине — компактный значок, подпись плавно выезжает при наведении  
- **Автопринятие трейда** скинов, купленных через SteamBalance (framework `1.0.9`, checkout `1.0.16`, skins `0.1.13`) — см. раздел ниже  
- Пункт **«Автопринятие трейда»** в меню трея  
- После `./install.sh` — ярлык **SteamBooster** в меню приложений и на рабочем столе  
- Иконка в **системном трее**, ПКМ: **Перезапустить** / **Выйти**  
- Терминал нужен только для установки и отладки (`steambooster`, `host.log`)  
- Бандлы upstream: framework `1.0.7`, checkout/addfunds/rateaccount обновлены; добавлены **skins** и **Новогодний ивент** (`booster-viral`)  
- Front-мост умеет `getRateAccountData` / `getFriends` / `openFriendChat` / `openTopup` (нужно для страницы ивента)

---

## Что работает

- Кнопка **Пополнить** и popup checkout в шапке Steam  
- Page-mods Store (addfunds / каталог-кнопка в nav)  
- **Каталог игр** на `steambalance.cc` через мост `window.SteamBooster`  
- **Новогодний ивент** — кнопка в супернаве и страница `steambalance.cc/booster/viral`  
- Оценка аккаунта и список друзей для ивента (через native bridge)  
- Skins: page-mods торговой площадки Steam Community, логотип SteamBalance на своих трейд-офферах  
- **Автопринятие трейда** купленных скинов (по согласию, выключено по умолчанию)  
- Native bridge: `net_fetch`, configs, bus, store country, purchaseKey, rate/friends/topup, trades  
- Запуск **с иконки** + **иконка в трее** (Перезапустить / Выйти)

Может отличаться от Windows: часть native-only фич, автообновление манифеста, точное поведение shell.

---

## Новогодний ивент

Промо SteamBalance на странице [steambalance.cc/booster/viral](https://steambalance.cc/booster/viral).

В клиенте Steam плагин `booster-viral` ставит в супернав кнопку **«Новогодний ивент»** (после вкладки профиля, со снежной анимацией). Клик открывает страницу ивента внутри Steam.

На странице ивента фронт ждёт полный `window.SteamBooster` (не только `isSteamBooster`):

| Метод | Зачем |
|-------|--------|
| `getRateAccountData` | «Оценить аккаунт» — снимок библиотеки/инвентаря/кошелька |
| `getFriends` | Список друзей для инвайтов и билетов |
| `openFriendChat` | Открыть чат с другом (текст инвайта копируется в буфер) |
| `openTopup` | Пополнение с страницы ивента без ухода в браузер |

Кнопка **«Оценить»** в супернаве (`booster-rateaccount`) ведёт на тот же ивент (`/c/3f4d` → `/booster/viral`): оценка аккаунта стала частью события, а не отдельной страницей.

Без этих методов SPA пишет вроде «Оценить аккаунт можно только в SteamBooster» или ивент ведёт себя неполно. Linux-хост ≥ `1.0.7-linux-host.15` их отдаёт.

---

## Автопринятие трейда

Скины, купленные через SteamBalance, приходят трейд-оффером от продавца (SalesPanel), и на принятие есть около 10 минут. Бустер может принять такой оффер сам.

Включается в любом из трёх мест (это одна настройка):

- галочка «Автоматически принимать трейд оффер от SteamBalance» в окне оплаты скина;
- переключатель **«Автопринятие трейда»** в меню бустера в Steam;
- пункт **«Автопринятие трейда»** в меню иконки в трее.

По умолчанию выключено. Хранится локально: `~/.local/share/steambooster/data/configs/booster-checkout__trade_auto_accept.json`.

Хост принимает оффер, только если всё сходится:

- оффер активный и входящий (не твой);
- ты ничего не отдаёшь;
- приходит ровно один предмет нужной игры, и он совпадает с купленным (`market_hash_name` / `assetid`).

Остальные офферы бустер не трогает. Куки и токен сессии Steam не попадают в JS и логи и уходят только на `steamcommunity.com` и `api.steampowered.com`. Вызывать операции `trades_*` может только `booster-checkout` в главном окне Steam.

О результате приходит системное уведомление (`notify-send`): «принят», «принят, подтвердите в Steam» (если включён мобильный Steam Guard) или «не принят, проверьте в Steam».

Бустер проверяет заказы раз в 20 с и сразу, когда Steam сообщает о новом оффере. На Linux Steam может не присылать это событие, тогда оффер принимается при следующей проверке.

---

## Требования

- Linux x86_64  
- Установленный **Steam** (нативный пакет предпочтительнее Flatpak)  
- **Python 3.10+** с модулем `venv`  
- Доступ к `http://127.0.0.1:8080` (CDP Steam CEF)  
- Для трея: **PyGObject** + **AppIndicator** (Ayatana или классический)

### Пакеты по дистрибутивам

**Arch / EndeavourOS / Manjaro**

```bash
sudo pacman -S steam python python-pip python-gobject libappindicator
# альтернатива трею: libayatana-appindicator
```

**Debian / Ubuntu / Linux Mint**

```bash
sudo apt update
sudo apt install steam-installer python3 python3-venv python3-pip \
  python3-gi gir1.2-appindicator3-0.1
# либо: gir1.2-ayatanaappindicator3-0.1
```

**Fedora**

```bash
sudo dnf install steam python3 python3-pip python3-gobject libappindicator-gtk3
```

**openSUSE**

```bash
sudo zypper install steam python3 python3-pip python3-venv \
  python3-gobject typelib-1_0-AppIndicator3-0_1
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

Скрипт положит файлы в `~/.local/share/steambooster`, создаст venv, поставит `requests` / `websockets`, установит лаунчер в `~/.local/bin/steambooster`, ярлык в меню приложений (и на рабочий стол, если есть `~/Desktop`), иконки и маркеры:

- `~/.local/share/Steam/.cef-enable-remote-debugging`
- `~/.steam/steam/.cef-enable-remote-debugging`

Убедись, что `~/.local/bin` в `PATH`:

```bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc   # или ~/.zshrc / config.fish
```

---

## Запуск

Обычный способ — **без терминала**:

1. Если Steam уже когда-то запускался без CDP — один раз полностью закрой его.  
2. Открой **SteamBooster** из меню приложений или с ярлыка на рабочем столе.  
3. В трее появится иконка SteamBooster.  
4. В клиенте Steam должны появиться кнопки Booster.

### Меню трея (ПКМ)

| Пункт | Действие |
|--------|----------|
| **Автопринятие трейда** | Вкл/выкл автопринятие трейд-офферов купленных скинов |
| **Перезапустить** | Перезапуск CDP-хоста (новый inject) |
| **Выйти** | Остановить хост, убрать Booster из всех окон Steam (без перезапуска Steam) и убрать иконку из трея |

Запасной запуск из терминала:

```bash
steambooster
tail -f ~/.local/share/steambooster/host.log
```

Ожидай строки вроде `✔ CDP`, `✔ injected shared/main/web`.

Остановка из терминала:

```bash
pkill -f "$HOME/.local/share/steambooster/host.py"
pkill -f "$HOME/.local/share/steambooster/tray.py"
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
# ПКМ по трею → Выйти  (или pkill host/tray)
# снова открой SteamBooster из меню
```

---

## Удаление

```bash
pkill -f "$HOME/.local/share/steambooster/host.py" || true
pkill -f "$HOME/.local/share/steambooster/tray.py" || true
rm -f ~/.local/bin/steambooster
rm -f ~/.local/share/applications/steambooster.desktop
rm -f ~/Desktop/steambooster.desktop "$HOME/Рабочий стол/steambooster.desktop" 2>/dev/null
rm -rf ~/.local/share/steambooster
rm -f ~/.local/share/icons/hicolor/*/apps/steambooster.png
# маркеры CEF можно оставить или удалить:
# rm -f ~/.local/share/Steam/.cef-enable-remote-debugging ~/.steam/steam/.cef-enable-remote-debugging
```

---

## Устройство

| Контекст Steam | Что инжектится |
|----------------|----------------|
| `SharedJSContext` | framework, `contextKind=shared` (relay) |
| `Steam` / SP Desktop | framework + checkout + rateaccount + addfunds + skins + viral |
| store / community / help | framework + addfunds + skins |
| `steambalance.cc` | мост `window.SteamBooster` (каталог) |

Bridge: `Runtime.addBinding('__sb_native')` → Python → `window.__sb_resolve`.

Версии бандлов в этом релизе: framework `1.0.9`, checkout `1.0.16`, addfunds `1.0.12`, rateaccount `1.0.8`, skins `0.1.13`, viral `1.0.0` (host `1.0.9-linux-host.20`).

Лаунчер `steambooster` поднимает `host.py` (CDP) и `tray.py` (AppIndicator). Трей использует системный `python3` + GI; хост — venv с `requests`/`websockets`.

---

## Troubleshooting

| Симптом | Что сделать |
|---------|-------------|
| Нет иконки в меню | `./install.sh` ещё раз; проверь `~/.local/share/applications/steambooster.desktop` |
| Нет иконки в трее | Поставь AppIndicator (см. пакеты выше), затем снова открой SteamBooster |
| Нет CDP на `:8080` | Закрой Steam, снова открой SteamBooster; проверь маркеры `.cef-enable-remote-debugging` |
| Нет кнопок | Смотри `host.log` на `injected main`; не подключай лишний DevTools к тем же target’ам |
| Каталог: `tickets_count` | Нужен хост ≥ `1.0.4-linux-host.8` с front-мостом; переустанови и перезапусти |
| Ивент: «только в SteamBooster» | Нужен хост ≥ `1.0.7-linux-host.15` с `getRateAccountData`; перезапусти `steambooster`, заново открой вкладку ивента |
| Трейд не принялся сам | Проверь, что автопринятие включено (трей/меню бустера); в `host.log` ищи `[trades]`. `no_session` — открой в Steam любую страницу Сообщества, чтобы обновилась сессия |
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
