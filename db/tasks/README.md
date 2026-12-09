# db/tasks — Персистентная очередь фоновых задач (ADR-004)

## Инварианты работы очереди
- **Конкурентный захват:** `TaskRepository.fetch_and_lock()` работает в короткой транзакции через `SELECT FOR UPDATE SKIP LOCKED` и фильтрует выборку по поддерживаемым текущей ревизией воркера парам `(task_type, schema_version)`.
- **Аренда (lease):** при захвате выставляется `locked_until = now + WORKER_LEASE_TIMEOUT_SECONDS`. При аварийном завершении (`SIGKILL`) задачу подхватывает другой воркер после истечения `locked_until` (семантика *At-least-once*).
- **Защита от зависших «вечных» задач:** если при перехвате по `locked_until` выполнено `attempts >= max_attempts`, задача переводится в `FAILED` (`LeaseExhaustedError`) без повторного запуска.
- **Оптимистичная фиксация:** `mark_done`, `mark_retry` и `mark_failed` обновляют строку только при совпадении `(id, status=PROCESSING, attempts)`, исключая перезапись состояния «проснувшимся» воркером после истечения аренды.
- **Производительность поллинга:** используются частичные индексы `idx_bgtask_pending_poll` (`status='PENDING'`) и `idx_bgtask_lease_reap` (`status='PROCESSING'`).

## Известное ограничение: `BigAutoField` и `Message-ID`
Первичный ключ `BackgroundTask.id` (`BigAutoField`) используется для детерминированного формирования заголовка SMTP `Message-ID` (`<task-{id}@{domain}>`).

Том БД `pgdata` закреплён как `external: true` (ADR-009), поэтому при штатной эксплуатации последовательность `tasks_backgroundtask_id_seq` монотонна. При полном пересоздании тома `pgdata` без восстановления дампа sequence сбросится в `1`, что теоретически способно вызвать коллизию `Message-ID` с письмами, отправленными ранее. На практике риск минимален (окно дедупликации почтовых серверов исчисляется днями), однако после аварийного пересоздания пустой БД в production рекомендуется сдвинуть sequence выше последнего известного `id`:

```sql
SELECT setval(pg_get_serial_sequence('tasks_backgroundtask', 'id'), <last_known_id> + 1000, true);
```