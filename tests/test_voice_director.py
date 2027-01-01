"""Offline tests for the voice director: python -m unittest discover -s tests -v."""

import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from test_semantic_pauses import FakeTTS, plugin_module


class FakeMiniMax(FakeTTS):
    """Mimics AstrBot's native MiniMax provider: get_audio builds the body in the same task."""

    def __init__(self, model="speech-2.8-hd"):
        super().__init__("minimax_tts_api")
        self.model_name = model
        self.bodies = []

        async def get_audio(text):
            self.bodies.append(json.loads(self._build_tts_stream_body(text)))
            return "voice.wav"

        self.get_audio = AsyncMock(side_effect=get_audio)

    def _build_tts_stream_body(self, text):
        return json.dumps({
            "model": self.model_name, "text": text, "language_boost": "auto",
            "voice_setting": {"speed": 1.0, "voice_id": "v"},
        })


class Conversations:
    def __init__(self, history):
        self.history = history

    async def get_curr_conversation_id(self, umo):
        return "cid"

    async def get_conversation(self, umo, cid):
        return SimpleNamespace(history=json.dumps(self.history))


class VoiceDirectorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.provider = FakeMiniMax()
        self.context = SimpleNamespace(
            llm_generate=AsyncMock(),
            get_all_tts_providers=lambda: [self.provider],
            conversation_manager=Conversations([
                {"role": "user", "content": "你能小声跟我说晚安吗"},
                {"role": "assistant", "content": "好呀"},
            ]),
        )
        self.plugin = plugin_module.TTSSanitizerPlugin(self.context, {
            "enabled": True, "voice_director": True, "translate_provider_id": "small",
            "tts_pause_markers": True, "enable_speak_tool": True, "max_length": 200,
        })

    def reply(self, data):
        text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        self.context.llm_generate.return_value = SimpleNamespace(completion_text=text)

    def prompts(self):
        kwargs = self.context.llm_generate.await_args.kwargs
        return kwargs["system_prompt"], kwargs["prompt"]

    async def test_one_call_gives_text_and_params(self):
        self.reply({"speak": True, "text": "(chuckle)晚安，<#0.4#>好梦。", "emotion": "calm"})
        speech, params = await self.plugin._prepare_speech("（笑了笑）晚安，好梦。", self.provider)
        self.assertEqual(speech, "(chuckle)晚安，<#0.4#>好梦。")
        self.assertEqual(params, {"emotion": "calm"})
        self.context.llm_generate.assert_awaited_once()

    async def test_wrapper_sends_params_to_minimax_body_only_for_that_call(self):
        self.reply({"speak": True, "text": "晚安。", "emotion": "sad", "speed": 0.8})
        self.plugin.config["director_speed"] = True
        self.plugin._wrap_provider(self.provider)
        await self.provider.get_audio("晚安。")
        body = self.provider.bodies[-1]
        self.assertEqual(body["voice_setting"], {"speed": 0.8, "voice_id": "v", "emotion": "sad"})
        self.assertEqual(json.loads(self.provider._build_tts_stream_body("x"))["voice_setting"],
                         {"speed": 1.0, "voice_id": "v"})
        self.plugin._unwrap_all_providers()
        self.assertFalse(hasattr(self.provider, "_tts_bilingual_original_build"))

    async def test_speak_false_skips_tts_and_keeps_text(self):
        self.reply({"speak": False})
        self.plugin._wrap_provider(self.provider)
        raw = self.provider._tts_bilingual_original_get_audio
        self.assertEqual(await self.provider.get_audio("```python\nprint(1)\n```"), "")
        raw.assert_not_awaited()

    async def test_bilingual_sets_language_and_boost(self):
        self.plugin.config.update(bilingual_tts=True, tts_language="粤语")
        self.reply({"speak": True, "text": "早晨。", "emotion": "auto"})
        speech, params = await self.plugin._prepare_speech("早上好。", self.provider)
        self.assertEqual((speech, params), ("早晨。", {"language_boost": "Chinese,Yue"}))
        self.assertIn("Cantonese", self.prompts()[0])

    async def test_context_and_current_message_reach_prompt(self):
        event = SimpleNamespace(unified_msg_origin="u", message_str="晚安~", get_group_id=lambda: "")
        plugin_module._CURRENT_EVENT.set(event)
        self.reply({"speak": True, "text": "晚安。"})
        await self.plugin._prepare_speech("晚安。", self.provider)
        _, user_prompt = self.prompts()
        self.assertIn("你能小声跟我说晚安吗", user_prompt)
        self.assertIn("用户这次说：晚安~", user_prompt)
        self.assertIn("私聊", user_prompt)

    async def test_bad_output_falls_back_to_old_flow(self):
        for bad in ("不是 JSON", '{"speak": true}', '{"speak": true, "text": ""}'):
            with self.subTest(bad=bad):
                self.context.llm_generate.reset_mock()
                self.context.llm_generate.side_effect = [
                    SimpleNamespace(completion_text=bad),
                    SimpleNamespace(completion_text="晚安，<#0.3#>好梦。"),
                ]
                speech, params = await self.plugin._prepare_speech("晚安，好梦。", self.provider)
                self.assertEqual((speech, params), ("晚安，<#0.3#>好梦。", {}))
                self.assertEqual(self.context.llm_generate.await_count, 2)

    async def test_timeout_falls_back(self):
        self.plugin.config["tts_pause_markers"] = False
        self.context.llm_generate.side_effect = asyncio.TimeoutError()
        self.assertEqual(await self.plugin._prepare_speech("晚安(笑)。", self.provider), ("晚安。", {}))

    async def test_filters_keep_tags_and_drop_bad_ones(self):
        self.reply({"speak": True, "text": "<#0.3#>（Chuckle）好呀233 (摸头) QAQ <#0.2#><#0.5#>嗯。<#1#>", "emotion": "joy"})
        speech, params = await self.plugin._prepare_speech("好呀233", self.provider)
        self.assertEqual(speech, "(chuckle)好呀哈哈 <#0.5#>嗯。")
        self.assertEqual(params, {})

    async def test_switches_remove_tags_and_options(self):
        self.plugin.config.update(tts_pause_markers=False, director_interjections=False, director_emotion=False)
        self.reply({"speak": True, "text": "(sighs)好吧，<#0.4#>听你的。", "emotion": "sad"})
        self.assertEqual(await self.plugin._prepare_speech("唉，好吧，听你的。", self.provider), ("好吧，听你的。", {}))
        system, _ = self.prompts()
        self.assertNotIn("<#秒数#>", system)
        self.assertNotIn("emotion", system)
        self.assertNotIn("(chuckle)", system)

    async def test_model_family_controls_emotions_and_tags(self):
        self.provider.model_name = "speech-2.6-hd"
        self.reply({"speak": True, "text": "(chuckle)晚安。", "emotion": "whisper"})
        self.assertEqual(await self.plugin._prepare_speech("晚安。", self.provider), ("晚安。", {"emotion": "whisper"}))
        self.assertNotIn("(chuckle)", self.prompts()[0])
        self.provider.model_name = "speech-2.8-turbo"
        self.assertEqual(await self.plugin._prepare_speech("晚安。", self.provider), ("(chuckle)晚安。", {"emotion": "calm"}))

    async def test_other_tts_gets_plain_text_only(self):
        other = FakeTTS("edge_tts")
        self.reply({"speak": True, "text": "(chuckle)晚安，<#0.4#>好梦。", "emotion": "happy", "speed": 1.5})
        self.assertEqual(await self.plugin._prepare_speech("晚安，好梦。", other), ("晚安，好梦。", {}))
        system, _ = self.prompts()
        self.assertNotIn("emotion", system)

    async def test_too_long_skips_without_call(self):
        self.plugin.config["max_length"] = 5
        self.assertEqual(await self.plugin._prepare_speech("这句话明显超过五个字了", self.provider), ("", {}))
        self.context.llm_generate.assert_not_awaited()

    async def test_longer_translation_is_still_spoken(self):
        self.plugin.config.update(max_length=20, bilingual_tts=True, tts_language="French")
        french = "Maître, vous m'entendez maintenant ?<#0.4#> Je reste ici avec vous."
        self.reply({"speak": True, "text": french, "emotion": "calm"})
        speech, params = await self.plugin._prepare_speech("主人，现在听得见吗？我在这陪你。", self.provider)
        self.assertEqual(speech, french)
        self.assertEqual(params["language_boost"], "French")

    async def test_speak_tool_ignores_length_limit(self):
        self.plugin.config["max_length"] = 5
        event = SimpleNamespace(plain_result=lambda v: v, chain_result=lambda v: v,
                                unified_msg_origin="u", message_str="念一段", get_group_id=lambda: "")
        line = "这句话明显超过五个字了。"
        voice = [[{"file": "voice.wav", "url": "voice.wav"}]]
        self.reply({"speak": True, "text": line})
        self.assertEqual([item async for item in self.plugin.speak_tool(event, line)], voice)
        self.plugin.config.update(voice_director=False, tts_pause_markers=False)
        self.assertEqual([item async for item in self.plugin.speak_tool(event, line)], voice)

    async def test_pause_only_script_is_skipped(self):
        self.reply({"speak": True, "text": "<#0.4#>QAQ"})
        self.assertEqual(await self.plugin._prepare_speech("晚安。", self.provider), ("", {}))

    async def test_needs_provider(self):
        self.plugin.config["translate_provider_id"] = ""
        self.assertEqual(await self.plugin._prepare_speech("晚安。", self.provider), ("晚安。", {}))
        self.context.llm_generate.assert_not_awaited()

    async def test_speak_tool_uses_director_and_params(self):
        self.reply({"speak": True, "text": "晚安。", "emotion": "calm"})
        event = SimpleNamespace(plain_result=lambda v: v, chain_result=lambda v: v,
                                unified_msg_origin="u", message_str="说晚安", get_group_id=lambda: "")
        output = [item async for item in self.plugin.speak_tool(event, "晚安。")]
        self.assertEqual(output, [[{"file": "voice.wav", "url": "voice.wav"}]])
        self.assertEqual(self.provider.bodies[-1]["voice_setting"].get("emotion"), None)  # not wrapped: raw provider
        self.assertIn("主动要发语音", self.prompts()[0])

    async def test_speak_tool_params_reach_wrapped_minimax(self):
        self.plugin._wrap_provider(self.provider)
        self.reply({"speak": True, "text": "晚安。", "emotion": "calm"})
        event = SimpleNamespace(plain_result=lambda v: v, chain_result=lambda v: v,
                                unified_msg_origin="u", message_str="说晚安", get_group_id=lambda: "")
        [item async for item in self.plugin.speak_tool(event, "晚安。")]
        self.assertEqual(self.provider.bodies[-1]["voice_setting"]["emotion"], "calm")
        self.context.llm_generate.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
