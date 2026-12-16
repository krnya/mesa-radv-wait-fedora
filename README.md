# Fedora 45 · Mesa RADV с ожиданием CP DMA для Navi 10

[Патч](radv-navi10-prefetch-wait.patch) для RX 5700 XT меняет поведение RADV на Navi 10 в графической очереди. Если последняя предвыборка шейдера ещё не получила ожидания, драйвер использует штатный барьер CP DMA. Причинная связь с зависаниями остаётся гипотезой.

**После настройки достаточно `sudo dnf upgrade`.** Системные пакеты обслуживают KDE, Wayland, нативные Steam, Proton и Wine. Flatpak использует собственную Mesa. Патч ядра, параметры запуска и ручная замена библиотек не нужны.

## Как обновляется репозиторий

[Workflow](.github/workflows/mesa.yml) каждые шесть часов и при push в основную ветку сверяет фактические индексы Fedora 45 stable updates (включая i686 и исходники) с подписанным `state.json` последней публикации. При прежних NVR, SHA256 патча и ревизии рецепта сборка пропускается.

1. Контроллер на GitHub сверяет SHA256 по цепочке metalink → repomd → primary → SRPM, подпись [ключом Fedora 45](https://fedoraproject.org/en/security/), SPEC с [Dist-Git](https://src.fedoraproject.org/rpms/mesa) по коммиту Koji и SHA512 из `sources`. Сохраняет конфигурацию Fedora, добавляет Release, ограничения смешивания и Patch9999. После `%autosetup` сверяет четыре файла с результатом строгого наложения патча.
2. Два GitHub-hosted runner восстанавливают чистые окружения по журналам Mock этой сборки Koji. Все RPM, включая готовые GCC и LLVM, проверяются ключом Fedora. Сборка без сети от обычного пользователя. Для i686 проверяются 32-битный ELF и целевая архитектура GCC. Лимит 2–4 потока, минимум 24 GiB свободного места, до 335 минут на архитектуру.
3. CI проверяет имена, EVR через librpm, набор файлов, зависимости, обе ICD и ELF. На одноразовом ключе тестирует подпись, установку штатного комплекта в чистый корень Fedora, переход на сборку с патчем и откат.
4. После проверки хешей артефактов отдельная задача подписывает RPM и SRPM, метаданные `createrepo_c`, состояние и клиентские файлы. Ключ доступен только на шаге подписи без сети. Перед деплоем повторно проверяются Fedora и предыдущее состояние. Pages получает один целый снимок с двумя последними поколениями, без debuginfo и debugsource. При ошибке до деплоя старый сайт остаётся доступен.

[Порядок версий RPM](https://rpm.org/docs/6.0.x/man/rpm-version.7) для одного Version — `2.fc45 < 2.fc45^rdnawait.1 < 2.fc45^rdnawait.2 < 2.fc45.1 < 3.fc45`. Epoch и приоритет репозитория не повышаются. Каждый наш подпакет конфликтует с другими EVR комплекта, включая другую разрядность.

**Обновления останавливаются целиком, если новая Mesa ещё не готова.** В [штатном плагине DNF5 Actions](https://dnf5.readthedocs.io/en/latest/libdnf5_plugins/actions.8.html) правило `goal_resolved` проверяет план до установки. Оно отклоняет обычные RPM Mesa, неполный комплект, отставание от Fedora и попытку обновления без источника wait. DNF заново проверяет метаданные репозитория при каждом обновлении. Если сайт недоступен, операция завершится ошибкой. При отказе подожди и повтори `sudo dnf upgrade`. Для диагностики посмотри последний запуск Actions.

**Это может задержать обновления безопасности всей системы.** Для срочного возврата к Fedora отключи защиту по инструкции ниже. Прямой вызов RPM, отключение плагинов и отдельные программные центры не входят в область этой проверки.

## Один раз на GitHub

- Основная ветка `main`. Защити её от посторонних изменений. В Settings → Actions разреши GitHub Actions для checkout, загрузки артефактов и deploy-pages. По умолчанию достаточно чтения содержимого. Только deploy получает `pages: write` и `id-token: write`. Запусков из pull request нет.
- Settings → Pages → Source → **GitHub Actions**. Сайт открывает для скачивания подписанные RPM, SRPM, метаданные, ключ и клиентские файлы.
- Settings → Environments → создай `rpm-signing` и `github-pages`. Разреши деплой только из ветки `main`. Для автоматических обновлений не включай обязательное ручное согласование. Проверь [лимиты Actions](https://docs.github.com/en/actions/reference/limits) и бюджет. Артефакты живут сутки. Два поколения по исходным размерам Fedora 26.3.2 занимают около 490 МБ. При 950 МБ workflow остановится до [лимита Pages](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits).
- Если это форк, замени адрес сайта в `ci/plan.py`, `radv-wait.repo`, `install-fedora.sh` и имя репозитория в командах ниже.

### Ключ подписи

Для этого репозитория полный отпечаток ключа — `D0E785F4B859D3B2D49FB4A5C1EB2AC3C4863986`. Перед установкой проверь его по независимому каналу. После публикации [открытый ключ](https://krnya.github.io/mesa-radv-wait-fedora/RPM-GPG-KEY-radv-wait) станет доступен на сайте. Следующие команды нужны только владельцу при создании нового репозитория.

На доверенной машине с GnuPG и уже авторизованным GitHub CLI запусти в Bash. Используй отдельный зашифрованный носитель для `GNUPGHOME`. Закрытый подключ для автоматической подписи без пароля передаётся по каналу прямо в секрет окружения. Главный ключ остаётся у тебя.

```bash
set -euo pipefail
umask 077
export GNUPGHOME="$PWD/mesa-signing"
mkdir -m 700 "$GNUPGHOME"
repo=krnya/mesa-radv-wait-fedora
gpg --batch --pinentry-mode loopback --passphrase '' --quick-generate-key \
  'Navi10 Fedora RPM <radv-wait@users.noreply.github.com>' rsa4096 cert 3y
fp=$(gpg --with-colons --list-secret-keys | awk -F: '$1=="fpr" && !fp {fp=$10} END {print fp}')
gpg --batch --pinentry-mode loopback --passphrase '' --quick-add-key "$fp" rsa3072 sign 2y
printf 'RPM_FINGERPRINT=%s\n' "$fp"
gpg --armor --export-secret-subkeys "$fp" | gh secret set RPM_SIGNING_KEY --env rpm-signing --repo "$repo"
gh variable set RPM_FINGERPRINT --body "$fp" --repo "$repo"
```

Запиши полный отпечаток отдельно. Не создавай этот каталог в Git, не вставляй ключ в чат. Храни резервную копию на зашифрованном носителе. До истечения двух лет продли срок подключа, обнови секрет, опубликуй через `force` и обнови публичный ключ клиентов с повторной проверкой отпечатка.

В [Actions → Fedora 45 Mesa](https://github.com/krnya/mesa-radv-wait-fedora/actions/workflows/mesa.yml) запусти Run workflow из `main` с **bootstrap** только для самой первой публикации. Жди успешного **deploy**. В дальнейшем `force` повышает ревизию того же NVR. `validate_only` запускает полную тестовую сборку без публикации даже без секрета. До настройки отпечатка push проверяет среды и `rpmbuild -bp`, расписание только следит за выпуском.

## Установка на Fedora 45 x86_64

Закрой игры и Steam. Для системной Mesa используй нативный Steam. Удали прежние ручные переопределения путей к драйверам. Если ставил сторонние сборки, сначала верни штатный комплект Fedora командой отката внизу.

Из доверенного клона этой ветки, после успешного deploy, в Bash под обычным пользователем выполни

```bash
sudo dnf install gnupg2 /usr/bin/curl vulkan-tools file
read -r -p 'Полный отпечаток при генерации ключа: ' fp
./install-fedora.sh "$fp" &&
  sudo dnf upgrade --refresh --best &&
  sudo dnf install --best mesa-vulkan-drivers.x86_64 mesa-vulkan-drivers.i686 &&
  mesa-status
```

Установщик проверяет отпечаток по независимой записи, подписи и совпадение файлов с клоном, затем ставит [конфигурацию DNF](radv-wait.repo), публичный ключ, [mesa-status](mesa-status) и правило проверки транзакций через `libdnf5-plugin-actions`. При запросе DNF сверь отпечаток. Перезапусти графический сеанс, чтобы процессы загрузили новые библиотеки. В дальнейшем достаточно **`sudo dnf upgrade`**.

## Проверка

```bash
mesa-status
rpm -q mesa-vulkan-drivers.x86_64 mesa-vulkan-drivers.i686
rpm -V mesa-vulkan-drivers.x86_64 mesa-vulkan-drivers.i686
rpm -qf /usr/lib{,64}/libvulkan_radeon.so
file /usr/lib{,64}/libvulkan_radeon.so
cat /usr/share/vulkan/icd.d/radeon_icd.{x86_64,i686}.json
vulkaninfo --summary
```

`PATCHED` означает согласованные RPM с `^rdnawait.N`, `STOCK` — штатный формат Release. `MIXED` указывает на расхождение сборок, `UNKNOWN` — на посторонний формат. Сверь отсутствующие архитектуры. Название версии в `vulkaninfo` само по себе не подтверждает наличие патча. Для работающей игры проверь пути через `grep libvulkan_radeon /proc/PID/maps`, подставив её PID.

CI проверяет установку и разрядность файлов. Отрисовку, переключение окон, работу 32-битного Wine и стабильность тестируй на RX 5700 XT.

## Откат и обслуживание

Вернуть комплект Fedora в одной транзакции можно так. Сначала посмотри план и прерви его, если он затрагивает посторонние пакеты.

```bash
sudo dnf --refresh --disable-plugin=actions --repo=fedora --repo=updates distro-sync 'mesa-*' &&
  sudo rm -f /etc/dnf/libdnf5-plugins/actions.d/radv-wait.actions /etc/yum.repos.d/radv-wait.repo /usr/local/libexec/radv-wait-guard
mesa-status
```

После отката при желании удали доверие через `sudo rpmkeys --delete "$fp"` с полным сохранённым отпечатком и убери `/etc/pki/rpm-gpg/RPM-GPG-KEY-radv-wait`. Для временного отката в пределах нашего репозитория посмотри `dnf --repo=radv-wait list --showduplicates 'mesa-*'`, затем `sudo dnf --refresh --disable-plugin=actions --repo=radv-wait downgrade 'mesa-*'`. Проверь набор до подтверждения. Следующее обычное обновление снова предложит актуальную версию.

При ошибке открой Summary и первый упавший шаг. `check` проверяет публикацию Fedora, подписи, SPEC, патч и возможное включение ожидания upstream. `build` показывает архитектуру и недостающие зависимости. `validate` проверяет комплект и DNF. `sign` проверяет ключ и прошлое состояние. `deploy` требует настроенных Pages. Не обходи проверки. При смене ветки Mesa проверь поведение CP DMA в upstream и применимость текущего патча, адаптируй патч и `SERIES`, запусти `validate_only`. Для изменений одной упаковки увеличь `RECIPE`. Если [расписание отключилось после 60 дней без активности в публичном репозитории](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows), включи его в Actions.

Перед сменой Fedora верни штатную Mesa. Для нового выпуска проверь ключ Fedora, stable compose и журналы обеих архитектур, обнови digest базового образа, `RELEASE`, список подпакетов и остальные вхождения `45` в CI, тестах, установщике и статусе. Проведи отдельную тестовую сборку. Для нового выпуска используй отдельный сайт или сохрани прежнее дерево и раздели подписанное состояние по выпускам.
