"""应用内可预期的错误。不要把密码或终端内容放进这些消息。"""


class ConfigError(Exception):
    """环境变量或 labs.yaml 无法使用。"""


class LabNotFound(Exception):
    """配置中没有这个实验 id。"""


class LabForbidden(Exception):
    """当前用户没有该实验的授权。"""


class LabUnavailable(Exception):
    """实验已发布，但实验平台上已经不存在或暂时读不到。"""


class NodeMissing(Exception):
    """当前实验里没有这个节点。"""


class NodeStopped(Exception):
    """节点没有处于运行中，不能打开控制台。"""

    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__(name)


class ConsoleRejected(Exception):
    """控制台目标不是当前实验平台返回的 telnet 地址。"""
