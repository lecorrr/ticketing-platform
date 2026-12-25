from datetime import UTC, datetime
from pathlib import Path

import pytest

from simulators.app import Simulators, SimulatorSettings
from simulators.bank import Payment
from tests.support.simulators import ENVIRONMENT


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimulatorSettings:
    for name, value in ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("SIMULATOR_MEMORY", str(tmp_path))
    return SimulatorSettings()


async def test_payments_are_remembered_when_the_simulators_were_restarted(
    settings: SimulatorSettings,
) -> None:
    before = Simulators(settings)
    app = before.app()
    async with app.router.lifespan_context(app):
        payment = before.bank.add(
            Payment(
                provider="monobank",
                ref="p2Kd",
                reference="01a2a6dd-64ac-76c3-b6cd-b7f64f2ef903",
                amount_kop=105000,
                callback_url="http://web:8080/v1/callbacks/monobank",
                return_url="http://localhost:8080/order",
                description="Квитки",
                until=datetime(2026, 12, 24, 12, tzinfo=UTC),
            )
        )
        assert before.bank.take(payment)
        assert before.bank.give_back(payment, 5000, "refund-1")

    after = Simulators(settings)
    app = after.app()
    async with app.router.lifespan_context(app):
        assert after.bank.payments == before.bank.payments
        assert after.bank.payments["monobank", "p2Kd"].refunded_kop == 5000
