"""The erasure guard's wording and who it applies to (journey audit CU-15, JD-7 A). The queries: tests/db."""

from unittest.mock import patch

import pytest

from services.tenant_management import customers
from shared.exceptions import BusinessRuleViolationError

_NONE_OPEN: dict[str, list[str]] = {"shipments": [], "claims": [], "refunds": []}


class TestPhrases:
    def test_each_kind_singular(self) -> None:
        phrases = customers._open_item_phrases({"shipments": ["C1"], "claims": ["DC-1"], "refunds": ["r1"]}, unpaid=True)

        assert phrases == [
            "an unpaid balance",
            "goods not yet collected (container C1)",
            "an open damage claim (DC-1)",
            "a refund still being processed",
        ]

    def test_each_kind_plural(self) -> None:
        phrases = customers._open_item_phrases(
            {"shipments": ["C1", "C2"], "claims": ["DC-1", "DC-2"], "refunds": ["a", "b", "c"]}, unpaid=False
        )

        assert phrases == [
            "goods not yet collected (containers C1, C2)",
            "open damage claims (DC-1, DC-2)",
            "3 refunds still being processed",
        ]

    def test_nothing_open(self) -> None:
        assert customers._open_item_phrases(_NONE_OPEN, unpaid=False) == []


class TestGuard:
    def _guard(self, open_items: dict[str, list[str]], unpaid: bool) -> None:
        with (
            patch.object(customers.repo, "customer_open_items", return_value=open_items),
            patch.object(customers.repo, "customer_has_unpaid_balance", return_value=unpaid),
        ):
            customers._refuse_self_erasure_while_open("t1", "c1")

    def test_one_item(self) -> None:
        with pytest.raises(BusinessRuleViolationError) as exc:
            self._guard(_NONE_OPEN, unpaid=True)

        assert exc.value.rule_id == "ACCOUNT_HAS_OPEN_ITEMS"
        assert (
            exc.value.message
            == "Your account can't be deleted yet: you have an unpaid balance. You can delete it once these are settled."
        )

    def test_two_items_joined_with_and(self) -> None:
        with pytest.raises(BusinessRuleViolationError) as exc:
            self._guard({**_NONE_OPEN, "claims": ["DC-1"]}, unpaid=True)

        assert "you have an unpaid balance and an open damage claim (DC-1)." in exc.value.message

    def test_nothing_open_passes(self) -> None:
        self._guard(_NONE_OPEN, unpaid=False)

    @pytest.mark.parametrize(
        ("actor_role", "checked"), [("customer", True), ("tenant_admin", False), ("nigeria_office_staff", False)]
    )
    def test_only_the_customers_own_request_is_checked(self, actor_role: str, checked: bool) -> None:
        with (
            patch.object(customers.repo, "get_customer_by_id", return_value={"id": "c1", "anonymised_at": None}),
            patch.object(customers, "_refuse_self_erasure_while_open") as guard,
            patch.object(customers.repo, "delete_unconsumed_invites_for_customer"),
            patch.object(customers.repo, "anonymise_customer_record"),
            patch.object(customers, "log_audit"),
        ):
            customers.anonymise_customer("t1", "c1", actor_id="u1", actor_role=actor_role)

        assert guard.called is checked

    def test_the_guard_runs_before_anything_is_erased(self) -> None:
        with (
            patch.object(customers.repo, "get_customer_by_id", return_value={"id": "c1", "anonymised_at": None}),
            patch.object(customers.repo, "customer_open_items", return_value={**_NONE_OPEN, "shipments": ["C1"]}),
            patch.object(customers.repo, "customer_has_unpaid_balance", return_value=False),
            patch.object(customers.repo, "anonymise_customer_record") as erase,
            pytest.raises(BusinessRuleViolationError),
        ):
            customers.anonymise_customer("t1", "c1", actor_id="u1", actor_role="customer")

        erase.assert_not_called()
