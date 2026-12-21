import config
from analysis_agent.model_http import post_json


class ToolModelClient:
    def __init__(self):
        self.base_url = (config._load_api_key("RESEARCH_TOOL_BASE_URL") or config.MIMO_BASE_URL).rstrip("/")
        self.api_key = config._load_api_key("RESEARCH_TOOL_API_KEY") or (
            config.MIMO_API_KEY if self.base_url == config.MIMO_BASE_URL.rstrip("/") else ""
        )
        self.model = config._load_api_key("RESEARCH_TOOL_MODEL") or config.MIMO_MODEL
        self.is_mimo = self.base_url == config.MIMO_BASE_URL.rstrip("/")

    def __call__(self, messages: list[dict], tools: list[dict], choice: str | dict) -> dict:
        if not self.api_key:
            raise ValueError("请配置支持工具调用的模型服务")
        payload = {
            "model": self.model,
            "messages": messages,
            "tools": tools,
            "tool_choice": choice,
            "temperature": 0,
            "max_tokens": 2000,
        }
        if self.is_mimo:
            payload["thinking"] = {"type": "disabled"}
        response = post_json(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            payload=payload,
            timeout=45,
            model=self.model,
            endpoint="research_tool",
        )
        return response["choices"][0]["message"]
