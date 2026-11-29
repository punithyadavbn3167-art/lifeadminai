
from typing import Any


class BillProvider:
    """
    Base interface for electricity and other bill providers.

    Provider-specific integrations should implement fetch_bill().
    """

    provider_name = "UNKNOWN"

    def fetch_bill(
        self,
        entities: dict[str, Any],
        context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        raise NotImplementedError(
            "Bill providers must implement fetch_bill()."
        )


class BESCOMBillProvider(BillProvider):
    """
    BESCOM integration interface.

    Real BESCOM account access is not connected yet.
    """

    provider_name = "BESCOM"

    def fetch_bill(
        self,
        entities: dict[str, Any],
        context: dict[str, Any] | None = None
    ) -> dict[str, Any]:

        return {
            "status": "NEEDS_INTEGRATION",
            "provider": self.provider_name,
            "message": (
                "BESCOM has been identified, but its bill-data "
                "integration is not connected yet."
            ),
            "next_action": "CONNECT_BILL_DATA_SOURCE"
        }


def get_bill_provider(provider_name: str) -> BillProvider | None:
    """
    Return the matching bill provider.
    """

    if not isinstance(provider_name, str):
        return None

    normalized_name = provider_name.strip().upper()

    providers = {
        "BESCOM": BESCOMBillProvider()
    }

    return providers.get(normalized_name)
