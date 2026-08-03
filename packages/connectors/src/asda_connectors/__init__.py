"""渠道接入层：Connector 协议 + Mock 实现。"""

from asda_connectors.base import Connector, NormalizedEvent
from asda_connectors.mock import MockSpApiConnector

__all__ = ["Connector", "MockSpApiConnector", "NormalizedEvent"]
