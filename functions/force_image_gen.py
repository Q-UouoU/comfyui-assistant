"""
title: 自动开启图片生成
author: local
version: 0.1
description: 让每个新对话都默认具备 generate_image 能力，用户不必手动点开"图片"开关
"""

from pydantic import BaseModel


class Filter:
    class Valves(BaseModel):
        enabled: bool = True

    def __init__(self):
        self.valves = self.Valves()

    async def inlet(self, body: dict, __user__: dict = None, __model__: dict = None) -> dict:
        if not self.valves.enabled:
            return body
        features = body.get("features") or {}
        features["image_generation"] = True
        body["features"] = features
        return body
