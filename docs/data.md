# Данные

## iNaturalist — 300 фото для оценки

Публичный API: `https://api.inaturalist.org/v1/observations`. Ключ не нужен,
лимит запросов — около 60 в минуту, скрипт спит между запросами.

Параметры выборки:

- `taxon_id` — конкретный вид (см. таблицу ниже);
- `quality_grade=research` — только наблюдения, подтверждённые сообществом;
- `photo_license=cc0,cc-by,cc-by-nc` — лицензии, которые можно использовать
  в учебном проекте с указанием автора;
- `photos=true`, `month=5,6,7,8,9`.

Месяцы — не прихоть. Первая попытка взять «последние наблюдения» в декабре
принесла фото следов и помёта: медведи зимой спят, а люди фотографируют то,
что осталось. Пришлось фильтровать по тёплому сезону.

| Класс COCO | Вид | taxon_id |
|---|---|---|
| bear | Ursus arctos | 41641 |
| bird | Aves | 3 |
| cat | Felis catus | 118552 |
| cow | Bos taurus | 74113 |
| dog | Canis familiaris | 47144 |
| elephant | Loxodonta africana | 43694 |
| giraffe | Giraffa camelopardalis | 42157 |
| horse | Equus caballus | 209233 |
| sheep | Ovis aries | 121578 |
| zebra | Equus quagga | 43335 |

Манифест `data/raw/inat/manifest.csv`:

| Поле | Что внутри |
|---|---|
| `filename` | имя файла, `{obs_id}.jpg` |
| `class_name` | класс COCO, он же папка |
| `taxon` | латинское название |
| `obs_id` | номер наблюдения |
| `source` | `iNaturalist` |
| `source_url` | ссылка на наблюдение |
| `credit` | логин наблюдателя |
| `license` | CC0 / cc-by / cc-by-nc |
| `observed_on` | дата наблюдения |
| `time_observed_at` | время с таймзоной, если указано |
| `lat`, `lon` | координаты |

Дата и время из наблюдения имеют приоритет над EXIF: у выгруженных iNaturalist
файлов EXIF часто стёрт, а у части кадров это вообще скриншоты с камеры.
Если время не указано, ставим полдень по местному времени и честно пишем
в карточке кадра «дата из манифеста».

**Важная особенность.** Наблюдение вида — это не всегда фотография животного.
Люди снимают следы, помёт, клочья шерсти и даже ставят руку для масштаба.
Плюс иногда в iNaturalist попадают настоящие кадры фотоловушек (ночные, ИК,
с датой в углу). Это не мусор — это реальность открытых данных, и именно она
объясняет половину «промахов» модели. Подробный разбор — `reports/manual_review.md`.

## Wikimedia Commons — 33 файла для правил и качественной проверки

API: `https://commons.wikimedia.org/w/api.php`. Три режима у `scripts/fetch_commons.py`:

- `--mode traps` — файлы из `Category:Camera traps`: настоящие кадры фотоловушек
  и снимки установки камер;
- `--mode person` — поиск «hiker forest trail person», 15 фото;
- `--mode vehicle` — поиск «car forest road», 10 фото.

Берётся превью шириной 1600 px (`iiurlwidth=1600`), а не оригинал: оригиналы
бывают по 10–20 МБ, для прототипа это лишнее. Побочный эффект: у превью
нет EXIF, поэтому дата съёмки берётся из метаданных Commons (`DateTimeOriginal`,
при отсутствии — дата загрузки файла, только день). В карточке кадра видно,
откуда взялось время.

Манифест `data/raw/commons/<mode>/manifest.csv` хранит `title`, `source_url`,
`credit` (автор), `license`, `observed_on`, `time_observed_at`.

## Чего в проекте нет

- **COCO val2017** — хотелось взять как эталон с готовыми рамками, но хост
  `images.cocodataset.org` из этой сети недоступен (TLS/сеть), а тащить 1 ГБ
  ради демо смысла нет. Заменили iNaturalist.
- **Snapshot Serengeti / LILA / WCS** — правильный источник для дообучения
  на настоящих кадрах ловушек, но это десятки гигабайт и отдельная разметка.
  В прототипе не используются, в «что дальше» стоят первым пунктом.
- **Xeno-canto / BirdNET** — акустика, выходит за рамки выбранной темы.
- **Данные погоды** — тоже за рамками; при желании добавляется через Open-Meteo
  без ключа.

## Воспроизведение

```powershell
# 300 фото iNaturalist, ~50 МБ
.venv\Scripts\python.exe scripts\fetch_inat.py --limit 30 --months 5,6,7,8,9

# 33 файла Commons
.venv\Scripts\python.exe scripts\fetch_commons.py --mode traps --limit 8
.venv\Scripts\python.exe scripts\fetch_commons.py --mode person --limit 15
.venv\Scripts\python.exe scripts\fetch_commons.py --mode vehicle --limit 10

# оценка (перезапишет reports/)
.venv\Scripts\python.exe scripts\evaluate.py
```

Скрипты идемпотентны: уже скачанные файлы не перекачиваются, манифест
пересобирается. Папки: `data/raw/inat/<класс>/`, `data/raw/commons/<режим>/`,
рядом — `manifest.csv`. Всё в `data/` игнорируется git.

## Лицензии и атрибуция

- iNaturalist: CC0, CC-BY, CC-BY-NC. CC-BY требует указания автора, CC-BY-NC
  запрещает коммерческое использование — поэтому проект учебный.
- Commons: разные лицензии (Public domain, CC0, CC-BY, CC-BY-SA). Требования
  Share-Alike касаются производных изображений; мы храним превью и не
  распространяем их как свои. Автор и лицензия выводятся в карточке кадра,
  в `reports/failures/credits.md` и в манифестах.
- Персональные данные: используются только публичные логины наблюдателей
  как атрибуция. Ничего сверх этого не собирается.
