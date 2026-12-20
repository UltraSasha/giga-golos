# Tasks

## 1. Сверка спецификаций с кодом

- [ ] 1.1 Сверить пороги и значения по умолчанию во всех спецификациях с `pisar/config.py` и константами `pisar/daemon.py`; проверка — каждое число в спецификациях найдено в коде
- [ ] 1.2 Сверить сценарии обработки текста и словаря с тестами `tests/test_textproc.py`, `tests/test_brain.py`, `tests/test_config.py`; проверка — `pytest -q tests` проходит, для каждого сценария text-processing и replacement-dictionary есть тест или пометка в design.md
- [ ] 1.3 Проверить, что `openspec validate baseline-specs --strict` проходит

## Workflow follow-up

- Пользователь просматривает спецификации и правит, если поведение описано не так, как он его видит.
- Архивировать изменение (`openspec archive baseline-specs`): требования переедут в `openspec/specs/`.
