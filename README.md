# Подготовка виртуальной машины

## Склонируйте репозиторий

Склонируйте репозиторий проекта и перейдите в его каталог:

```
git clone https://github.com/Devgeneer/mle-project-sprint-4-v001.git
cd mle-project-sprint-4-v001
```

## Активируйте виртуальное окружение

Создайте виртуальное окружение:

```
python3 -m venv env_recsys_start
```

Активируйте его:

```
. env_recsys_start/bin/activate
```

Установите зависимости:

```
pip install -r requirements.txt
```

## Скачайте файлы с данными

Для работы нужны три файла. Скачайте их в директорию `data/`:

- [tracks.parquet](https://storage.yandexcloud.net/mle-data/ym/tracks.parquet)
- [catalog_names.parquet](https://storage.yandexcloud.net/mle-data/ym/catalog_names.parquet)
- [interactions.parquet](https://storage.yandexcloud.net/mle-data/ym/interactions.parquet)

```
mkdir -p data
wget -O data/tracks.parquet https://storage.yandexcloud.net/mle-data/ym/tracks.parquet
wget -O data/catalog_names.parquet https://storage.yandexcloud.net/mle-data/ym/catalog_names.parquet
wget -O data/interactions.parquet https://storage.yandexcloud.net/mle-data/ym/interactions.parquet
```

## Настройте переменные S3

Скопируйте `.env_example` в `.env` и заполните свои ключи:

```
cp .env_example .env
```

Ноутбук и сервисы читают `.env` сами. Для терминала переменные можно загрузить так:

```
source ./load_s3_env.sh
```

Если локальных файлов рекомендаций нет, сервисы скачают их из S3 по пути `recsys/recommendations/`.

## Запустите Jupyter Lab

```
jupyter lab --ip=0.0.0.0 --no-browser
```

# Расчёт рекомендаций

Расчет выполняется в `recommendations.ipynb`. Откройте ноутбук и выполните ячейки сверху вниз.

Результат части 1:

- `items.parquet` и `events.parquet` сохраняются в `data/` и выгружаются в S3 по пути `recsys/data/`;
- рекомендации `top_popular.parquet`, `personal_als.parquet`, `similar.parquet` и `recommendations.parquet` сохраняются в `data/recommendations/` и выгружаются в S3 по пути `recsys/recommendations/`.

# Сервис рекомендаций

Сервис не обучает модели заново, он читает уже посчитанные файлы из `data/recommendations/`
(`top_popular.parquet`, `recommendations.parquet`, `similar.parquet`). Если локального файла нет,
тот же ключ скачивается из S3 (`recsys/recommendations/`) по данным из `.env`

Нужны три процесса. Запускайте их из корня репозитория в разных терминалах:

```
uvicorn services.events_service:app --port 8020
uvicorn services.features_service:app --port 8010
uvicorn recommendations_service:app --port 8000
```

Порты:

- `8000` - сервис рекомендаций
- `8010` - похожие треки
- `8020` - онлайн-события.

Назначение сервисов:

- `services/events_service.py` хранит последние онлайн-события пользователя в памяти
- `services/features_service.py` отдает похожие треки из `similar.parquet`
- `recommendations_service.py` собирает офлайн, онлайн и смешанную выдачу
- `services/recsys_store.py` загружает parquet локально или из S3

Перед запросами запустите все три процесса. Для `POST /recommendations` нужны `events_service` и `features_service`.

Основные запросы:

```
POST http://127.0.0.1:8000/recommendations_offline?user_id=0&k=100
POST http://127.0.0.1:8000/recommendations_online?user_id=0&k=100
POST http://127.0.0.1:8000/recommendations?user_id=0&k=100
POST http://127.0.0.1:8020/put?user_id=0&item_id=53404
POST http://127.0.0.1:8020/get?user_id=0&k=3
POST http://127.0.0.1:8010/similar_items?item_id=53404&k=10
```

Три типа выдачи `POST /recommendations`:

- нет персональных рекомендаций - `top_popular`;
- есть история, нет онлайн-событий - персональные рекомендации из `recommendations.parquet`;
- есть последние события - онлайн и офлайн чередуются: онлайн на нечётных позициях, офлайн на чётных; дубликаты удаляются, список обрезается до `k`.

# Инструкции для тестирования сервиса

Код для тестирования сервиса находится в файле `test_service.py`.
Сначала запустите три сервиса, затем из корня репозитория выполните:

```
python test_service.py
```

Скрипт проверяет три сценария:

- пользователь без персональных рекомендаций (`999999999`) получает `top_popular`;
- пользователь с персональными рекомендациями, но без онлайн-истории получает персональный top-k из `recommendations.parquet` через `POST /recommendations`;
- после трёх онлайн-событий `POST /recommendations` смешивает онлайн и офлайн: первая позиция берётся из онлайн-рекомендаций, дубликатов нет, длина не больше `k`.

Вывод теста сохраняется в `test_service.log`.
