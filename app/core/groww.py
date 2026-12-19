from growwapi import GrowwAPI
import pyotp
from app.config import settings  

class GrowwClient:
    def __init__(self):
        self.client = None
        self._authenticate()

    def _authenticate(self) -> None:
        try:
            
            totp = pyotp.TOTP(
                settings.GROWW_TOTP_SECRET
            ).now()

            access_token = GrowwAPI.get_access_token(
                api_key=settings.GROWW_TOTP_TOKEN,
                totp=totp
            )

            self.client = GrowwAPI(access_token)
        except Exception as e:
            print(f"Authentication failed: {e}")
            raise

    def get_order_list(self, page: int = 0, page_size: int = 100) -> list[dict]:
        """Return only orders whose order_status is EXECUTED."""
        orders = []
        successful_orders = []
        current_page = page
        while True:
            response = self.client.get_order_list(
                page=current_page, page_size=page_size, segment=GrowwAPI.SEGMENT_CASH
            )
            batch = response.get("order_list", [])
            orders.extend(batch)
            if len(batch) < page_size:
                break
            current_page += 1

        for order in orders:
            if order.get("order_status") == "EXECUTED":
                successful_orders.append(order)

        return successful_orders
        
        

    def get_holding(self) -> list[dict]:
        response = self.client.get_holdings_for_user(timeout=5)
        return response.get("holdings", [])


# Global singleton instance
groww_client = GrowwClient()