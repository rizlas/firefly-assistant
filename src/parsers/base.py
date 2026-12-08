import json
from abc import ABC, abstractmethod
from typing import Union

from src.firefly.models import Transaction
from src.firefly.client import FireflyClient

from .types import (
    PrepaidCardBehavior,
    StandardCardBehavior,
    TransactionType,
    TransferType,
)


class BaseParser(ABC):
    def __init__(
        self,
        asset_account,
        firefly_client,
        card_behavior: Union[StandardCardBehavior, PrepaidCardBehavior],
    ):
        """
        Args:
            asset_account: Asset account from which transactions originate
            firefly_client: Firefly API client
            card_type: CardType enum that defines the behavior
        """
        self.firefly_client: FireflyClient = firefly_client
        self.asset_account = asset_account
        self.behavior = card_behavior

    @abstractmethod
    def parse(self, file_path) -> list[Transaction]:
        """
        Parse transactions from file.

        Args:
            file_path: Path to file to parse

        Returns:
            List of Transaction objects
        """
        pass

    def export_to_json(self, transactions, output_path):
        """Export transactions to JSON file.

        Args:
            transactions: List of Transaction objects
            output_path: Path where to save JSON file
        """
        data = [t.to_json() for t in transactions]
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)

    def classify_transaction(
        self, amount: float, raw_account: str
    ) -> tuple[str, float]:
        """
        Classify transaction based on amount sign and card type.

        Args:
            amount: Raw amount from Excel (with sign)
            raw_account: Raw merchant name or raw transfer account name

        Returns:
            Tuple of (transaction_type, final_amount)
            - transaction_type: "withdrawal", "deposit", or "transfer"
            - transfer_type: "in" or "out" if any
            - final_amount: Absolute amount (always positive for Firefly)
        """
        final_amount = abs(amount)

        if self.behavior.all_positive:
            # Standard card: all positive, all expenses
            return TransactionType.EXPENSE, None, final_amount
        else:
            # Prepaid card: check keywords FIRST (before sign)
            # This handles cases where recharges appear as negative
            contains, direction = self._check_transfer_specs(raw_account)
            if contains:
                return TransactionType.TRANSFER, direction, final_amount

            # No keyword match: use sign to determine type
            if amount < 0:
                # Negative without keyword = expense
                return TransactionType.EXPENSE, None, final_amount
            else:
                positive_amounts_type = TransactionType.REFUND
                # Positive without keyword = use fallback
                # positive_is_transfer: Fallback for positive amounts without keywords
                #      True = transfer, False = refund
                if self.behavior.positive_is_transfer:
                    positive_amounts_type = TransactionType.TRANSFER

                return positive_amounts_type, TransferType.IN, final_amount

    def _check_transfer_specs(self, raw_account: str) -> bool:
        """
        Check if merchant name contains any transfer keyword.

        Args:
            raw_account: Raw merchant name or raw transfer account name

        Returns:
            True and direction if any keyword matches
        """
        spec = self._match_transfer_spec(raw_account)
        if spec is None:
            return False, None
        return True, spec["direction"]

    def _match_transfer_spec(self, raw_account: str) -> dict | None:
        """Return the first transfer spec whose keyword is in raw_account."""
        for spec in getattr(self.behavior, "transfer_specs", None) or []:
            if spec["keyword"].lower() in raw_account.lower():
                return spec
        return None

    def build_fee_transaction(
        self, tx: Transaction, raw_account: str
    ) -> Transaction | None:
        """
        Build the fee charged for a transfer, if its transfer spec defines one.

        The fee gets an external_id derived from the transfer's, so it is
        deduplicated together with it, and keeps the transfer's id in
        parent_id so that the two can be linked in Firefly once created.

        Args:
            tx: The transfer the fee belongs to
            raw_account: Raw account name the transfer spec was matched on

        Returns:
            A withdrawal Transaction, or None if no fee is configured
        """
        # Parsers store the type as its string value, not as the enum
        if tx.type != TransactionType.TRANSFER.value:
            return None

        spec = self._match_transfer_spec(raw_account)
        fee = (spec or {}).get("fee")
        if not fee:
            return None

        return Transaction(
            id=f"{tx.id}-fee",
            parent_id=tx.id,
            date=tx.date,
            description=fee.get("description", ""),
            source_account=fee.get("source_account") or tx.source_account,
            dest_account=fee["destination_account"],
            account_mapping=fee["destination_account"],
            enable_mapping=False,
            total=float(fee["amount"]),
            type=TransactionType.EXPENSE.value,
            card=tx.card,
            category=fee.get("category"),
            tags=fee.get("tags"),
        )

    def auto_categorize(self, merchant_name: str):
        """
        Auto-categorize transaction based on merchant name.

        Args:
            merchant_name: Merchant name

        Returns:
            Category name or None if no match
        """

        auto_cat_config = getattr(self.firefly_client, "auto_categories", {})

        if not auto_cat_config.get("enabled", False):
            return None

        rules = auto_cat_config.get("rules", [])
        if not rules:
            return None

        for rule in rules:
            category = rule.get("category")
            keywords = rule.get("keywords", [])

            for keyword in keywords:
                if keyword.lower() in merchant_name.lower():
                    return category

        return None
