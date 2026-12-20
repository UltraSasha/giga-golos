import pytest


@pytest.fixture(autouse=True)
def no_real_migration(monkeypatch, request):
    """Перенос «Гига Писарь → Гига Голос» в тестах не должен трогать настоящую домашнюю
    папку: runtime.main и daemon.main зовут rename.migrate(). Тесты самого переноса
    просят настоящую функцию фикстурой real_migrate."""
    if "real_migrate" in request.fixturenames:
        return
    from pisar import rename
    monkeypatch.setattr(rename, "migrate", lambda: [])


@pytest.fixture
def real_migrate():
    return True
