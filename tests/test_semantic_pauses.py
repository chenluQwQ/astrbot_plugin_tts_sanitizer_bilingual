"""Offline regression tests: python -m unittest discover -s tests -v.

Only AstrBot's imports/decorators are stubbed; the real plugin pipeline runs
against fake LLM and TTS providers without credentials or network access.
"""

import asyncio
import importlib.util
import json
import logging
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch


def load_plugin():
    names = (
        "astrbot", "astrbot.api", "astrbot.api.event", "astrbot.api.star",
        "astrbot.api.message_components", "astrbot.core", "astrbot.core.config",
        "astrbot.core.config.astrbot_config",
    )
    modules = {name: ModuleType(name) for name in names}
    decorator = lambda *args, **kwargs: lambda function: function
    modules["astrbot.api"].logger = logging.getLogger("tts_test")
    modules["astrbot.api.event"].filter = SimpleNamespace(
        llm_tool=decorator, on_astrbot_loaded=decorator, command=decorator,
        on_decorating_result=decorator,
    )
    modules["astrbot.api.event"].AstrMessageEvent = object
    modules["astrbot.api.event"].MessageEventResult = object

    class Star:
        def __init__(self, context):
            self.context = context

    modules["astrbot.api.star"].Star = Star
    modules["astrbot.api.star"].Context = object
    modules["astrbot.api.star"].register = decorator
    modules["astrbot.core.config.astrbot_config"].AstrBotConfig = dict
    modules["astrbot.api.message_components"].Record = lambda **kwargs: kwargs
    root = Path(__file__).resolve().parents[1]
    package = ModuleType("tts_plugin_under_test")
    package.__path__ = [str(root)]
    modules["tts_plugin_under_test"] = package
    spec = importlib.util.spec_from_file_location("tts_plugin_under_test.main", root / "main.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module


plugin_module = load_plugin()


class FakeTTS:
    def __init__(self, kind="minimax_tts_api", streaming=False):
        self.provider_config = {"type": kind}
        self.streaming = streaming
        self.get_audio = AsyncMock(return_value="voice.wav")
        self.streamed = []

    def support_stream(self):
        return self.streaming

    async def get_audio_stream(self, text_queue, audio_queue):
        while (text := await text_queue.get()) is not None:
            self.streamed.append(text)
        await audio_queue.put(None)


class SemanticPauseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.provider = FakeTTS()
        self.context = SimpleNamespace(
            llm_generate=AsyncMock(),
            get_all_tts_providers=lambda: [self.provider],
        )
        self.plugin = plugin_module.TTSSanitizerPlugin(self.context, {
            "enabled": True, "tts_pause_markers": True,
            "translate_provider_id": "small-model", "enable_speak_tool": True,
        })

    def reply(self, text):
        self.context.llm_generate.return_value = SimpleNamespace(completion_text=text)

    async def test_punctuation_never_inserts_fixed_pauses(self):
        filtered = self.plugin.filter_text("你好，今天好吗？\n慢慢来……")
        self.assertNotIn("<#", filtered)
        self.context.llm_generate.assert_not_awaited()

    async def test_filter_preserves_natural_punctuation_before_spaces(self):
        self.assertEqual(self.plugin.filter_text("Hello, world; take your time."), "Hello, world; take your time.")
        self.assertEqual(self.plugin.filter_text("你好， 慢慢来。"), "你好， 慢慢来。")
        self.assertEqual(self.plugin.filter_text("你好，，世界。"), "你好，世界。")

    async def test_model_selects_fractional_pauses(self):
        original = "别着急。我会陪你。"
        annotated = "别着急。<#0.35#>我会陪你。"
        self.reply(annotated)
        self.assertEqual(await self.plugin._prepare_tts_text(original, self.provider), annotated)
        self.assertEqual(self.context.llm_generate.await_args.kwargs["prompt"], original)
        self.assertEqual(self.context.llm_generate.await_args.kwargs["chat_provider_id"], "small-model")

    async def test_model_can_choose_no_pauses(self):
        original = "早上好，今天也加油呀！"
        self.reply(original)
        self.assertEqual(await self.plugin._prepare_tts_text(original, self.provider), original)
        self.context.llm_generate.assert_awaited_once()

    async def test_invalid_model_output_falls_back(self):
        original = "你好，朋友。"
        invalid = [
            "", None, "改写了原文", "你好朋友。", '"你好，朋友。"',
            "```你好，朋友。```", "你好，朋友。解释", "Hello, friend.",
            "<#0.3#>你好，朋友。", "你好，朋友。<#0.3#>",
            "你好<#0.2#>，<#0.3#>朋友。", "你好<#0.2#><#0.3#>，朋友。",
            "你好，<#0#>朋友。", "你好，<#100#>朋友。", "你好，<#-1#>朋友。",
            "你好，<#0.123#>朋友。", "你好，<#nan#>朋友。", "你好，<#.3#>朋友。",
            "你好，<break time='0.3s'/>朋友。",
        ]
        for output in invalid:
            with self.subTest(output=output):
                self.reply(output)
                self.assertEqual(await self.plugin._prepare_tts_text(original, self.provider), original)

    async def test_valid_decimal_boundaries_and_multiple_pauses(self):
        for duration in ("0.01", "0.1", "1", "1.25", "99.99"):
            with self.subTest(duration=duration):
                self.assertTrue(self.plugin._valid_pause_output(
                    "先想想。再试试。好。",
                    f"先想想。<#{duration}#>再试试。<#0.24#>好。",
                ))

    async def test_missing_provider_uses_plain_text(self):
        self.plugin.config["translate_provider_id"] = ""
        self.assertEqual(await self.plugin._prepare_tts_text("你好，世界。", self.provider), "你好，世界。")
        self.context.llm_generate.assert_not_awaited()

    async def test_model_failure_and_timeout_use_plain_text(self):
        for error in (RuntimeError("offline"), asyncio.TimeoutError()):
            with self.subTest(error=type(error).__name__):
                self.context.llm_generate.side_effect = error
                self.assertEqual(await self.plugin._prepare_tts_text("你好。", self.provider), "你好。")

    async def test_cancellation_propagates(self):
        self.context.llm_generate.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.plugin._prepare_tts_text("你好。", self.provider)

    async def test_other_tts_never_gets_markers(self):
        self.provider.provider_config["type"] = "edge_tts"
        self.assertEqual(await self.plugin._prepare_tts_text("你好，<#2#>世界。", self.provider), "你好，世界。")
        self.context.llm_generate.assert_not_awaited()

    async def test_minimax_class_detection(self):
        legacy = type("ProviderMiniMaxTTSAPI", (), {})()
        self.assertTrue(self.plugin._is_minimax_provider(legacy))

    async def test_pause_switch_off_does_not_call_model(self):
        self.plugin.config["tts_pause_markers"] = False
        self.assertEqual(await self.plugin._prepare_tts_text("你好，<#2#>世界。", self.provider), "你好，世界。")
        self.context.llm_generate.assert_not_awaited()

    async def test_plugin_disabled_passes_through(self):
        self.plugin.config["enabled"] = False
        original = "你好，<#2#>世界。"
        self.assertEqual(await self.plugin._prepare_tts_text(original, self.provider), original)
        self.context.llm_generate.assert_not_awaited()

    async def test_old_markers_removed_before_filtering_and_planning(self):
        self.reply("你好，<#0.22#>世界。")
        self.assertEqual(await self.plugin._prepare_tts_text("你好，<#2#>世界。", self.provider), "你好，<#0.22#>世界。")
        self.assertEqual(self.context.llm_generate.await_args.kwargs["prompt"], "你好，世界。")

    async def test_length_checks_exclude_generated_markers(self):
        self.plugin.config["max_length"] = 6
        self.reply("你好，<#0.35#>世界。")
        self.assertEqual(await self.plugin._prepare_tts_text("你好，世界。", self.provider), "你好，<#0.35#>世界。")
        self.context.llm_generate.reset_mock()
        self.assertEqual(await self.plugin._prepare_tts_text("你好，整个世界。", self.provider), "")
        self.context.llm_generate.assert_not_awaited()

    async def test_empty_and_processing_limit_skip_model(self):
        self.plugin.config.update(max_processing_length=10, bilingual_tts=True)
        for text in ("", "(动作)", "a" * 11, "«TTS»hi«/TTS»"):
            with self.subTest(text=text):
                # Filter-only content is checked after translation; disable it for that case.
                self.plugin.config["bilingual_tts"] = text != "(动作)"
                self.assertEqual(await self.plugin._prepare_tts_text(text, self.provider), "")
        self.context.llm_generate.assert_not_awaited()

    async def test_translation_and_pauses_use_one_call(self):
        self.plugin.config["bilingual_tts"] = True
        self.reply(json.dumps({
            "translation": "Don't worry. I'm here.",
            "speech": "Don't worry.<#0.3#> I'm here.",
        }))
        result = await self.plugin._prepare_tts_text("别担心。我在。", self.provider)
        self.assertEqual(result, "Don't worry.<#0.3#> I'm here.")
        self.context.llm_generate.assert_awaited_once()
        self.assertEqual(self.context.llm_generate.await_args.kwargs["prompt"], "别担心。我在。")

    async def test_combined_failure_uses_original_without_second_call(self):
        self.plugin.config["bilingual_tts"] = True
        for output in ('not json', '[]', '{}', '{"translation": null}', ''):
            with self.subTest(output=output):
                self.context.llm_generate.reset_mock()
                self.reply(output)
                self.assertEqual(await self.plugin._prepare_tts_text("别担心。我在。", self.provider), "别担心。我在。")
                self.context.llm_generate.assert_awaited_once()
        self.context.llm_generate.reset_mock()
        self.context.llm_generate.side_effect = asyncio.TimeoutError()
        self.assertEqual(await self.plugin._prepare_tts_text("别担心。我在。", self.provider), "别担心。我在。")
        self.context.llm_generate.assert_awaited_once()

    async def test_combined_bad_pauses_keep_translation(self):
        self.plugin.config["bilingual_tts"] = True
        for speech in (None, "Different words.", "Don't worry.<#0.001#> I'm here.", "<#0.3#>Don't worry. I'm here."):
            with self.subTest(speech=speech):
                self.context.llm_generate.reset_mock()
                self.reply(json.dumps({"translation": "Don't worry. I'm here.", "speech": speech}))
                self.assertEqual(await self.plugin._prepare_tts_text("别担心。我在。", self.provider), "Don't worry. I'm here.")
                self.context.llm_generate.assert_awaited_once()

    async def test_combined_accepts_no_pauses_and_json_fences(self):
        self.plugin.config["bilingual_tts"] = True
        self.reply('```json\n' + json.dumps({"translation": "Hello, world.", "speech": "Hello, world."}) + '\n```')
        self.assertEqual(await self.plugin._prepare_tts_text("你好，世界。", self.provider), "Hello, world.")
        self.context.llm_generate.assert_awaited_once()

    async def test_combined_filter_changes_fall_back_to_clean_translation(self):
        self.plugin.config["bilingual_tts"] = True
        self.reply(json.dumps({"translation": "Hello (smiles), world.", "speech": "Hello (smiles),<#0.3#> world."}))
        self.assertEqual(await self.plugin._prepare_tts_text("你好，世界。", self.provider), "Hello , world.")
        self.context.llm_generate.assert_awaited_once()

    async def test_combined_length_limit_counts_translation_only(self):
        self.plugin.config.update(bilingual_tts=True, max_length=13)
        self.reply(json.dumps({"translation": "Hello, world.", "speech": "Hello,<#0.3#> world."}))
        self.assertEqual(await self.plugin._prepare_tts_text("你好，世界。", self.provider), "Hello,<#0.3#> world.")
        self.plugin.config["max_length"] = 12
        self.assertEqual(await self.plugin._prepare_tts_text("你好，世界。", self.provider), "")

    async def test_wrapper_and_unwrap(self):
        raw = self.provider.get_audio
        self.reply("别担心。<#0.3#>我在。")
        self.plugin._wrap_provider(self.provider)
        await self.provider.get_audio("别担心。我在。")
        raw.assert_awaited_once_with("别担心。<#0.3#>我在。")
        self.plugin._unwrap_all_providers()
        self.assertIs(self.provider.get_audio, raw)

    async def test_tool_processes_once_with_or_without_wrapper(self):
        event = SimpleNamespace(plain_result=lambda value: value, chain_result=lambda value: value)
        for wrapped in (False, True):
            with self.subTest(wrapped=wrapped):
                self.context.llm_generate.reset_mock()
                self.reply("别担心。<#0.3#>我在。")
                if wrapped:
                    self.plugin._wrap_provider(self.provider)
                output = [item async for item in self.plugin.speak_tool(event, "别担心。我在。")]
                self.assertEqual(output, [[{"file": "voice.wav", "url": "voice.wav"}]])
                self.context.llm_generate.assert_awaited_once()
                raw = getattr(self.provider, "_tts_bilingual_original_get_audio", self.provider.get_audio)
                raw.assert_awaited_with("别担心。<#0.3#>我在。")

    async def test_tool_language_override_and_caption(self):
        self.reply(json.dumps({
            "translation": "Don't worry. I'm here.",
            "speech": "Don't worry.<#0.3#> I'm here.",
        }))
        event = SimpleNamespace(plain_result=lambda value: value, chain_result=lambda value: value)
        output = [item async for item in self.plugin.speak_tool(
            event, "别担心。我在。", language="英语", caption="Don't worry. I'm here."
        )]
        self.context.llm_generate.assert_awaited_once()
        self.assertEqual(output[0], "Don't worry. I'm here.")
        self.provider.get_audio.assert_awaited_once_with("Don't worry.<#0.3#> I'm here.")
        self.assertIn("English", self.context.llm_generate.await_args_list[0].kwargs["system_prompt"])

    async def test_tool_already_translated_only_plans_pauses(self):
        self.plugin.config["bilingual_tts"] = True
        self.reply("Don't worry.<#0.3#> I'm here.")
        result = await self.plugin._prepare_tts_text(
            "Don't worry. I'm here.", self.provider, language="English", tool=True
        )
        self.assertEqual(result, "Don't worry.<#0.3#> I'm here.")
        self.context.llm_generate.assert_awaited_once()

    async def test_other_tts_still_translates_without_pause_call(self):
        self.plugin.config["bilingual_tts"] = True
        self.provider.provider_config["type"] = "edge_tts"
        self.reply("Hello, world.")
        self.assertEqual(await self.plugin._prepare_tts_text("你好，世界。", self.provider), "Hello, world.")
        self.context.llm_generate.assert_awaited_once()

    async def test_generated_pause_digits_are_not_filtered(self):
        self.plugin.config["replacement_words"] = ["35|不应出现"]
        self.plugin._compile_patterns()
        self.reply("别担心。<#0.35#>我在。")
        self.assertEqual(await self.plugin._prepare_tts_text("别担心。我在。", self.provider), "别担心。<#0.35#>我在。")

    async def test_stream_model_failure_keeps_audio_flow(self):
        self.provider.streaming = True
        self.context.llm_generate.side_effect = RuntimeError("offline")
        self.plugin._wrap_provider(self.provider)
        texts, audio = asyncio.Queue(), asyncio.Queue()
        texts.put_nowait("别担心。我在。")
        texts.put_nowait(None)
        await asyncio.wait_for(self.provider.get_audio_stream(texts, audio), timeout=1)
        self.assertEqual(self.provider.streamed, ["别担心。我在。"])
        self.assertIsNone(audio.get_nowait())

    async def test_stream_processes_each_segment_once_and_finishes(self):
        self.provider.streaming = True
        self.context.llm_generate.side_effect = [
            SimpleNamespace(completion_text="别担心。<#0.3#>我在。"),
            SimpleNamespace(completion_text="你好呀。"),
        ]
        self.plugin._wrap_provider(self.provider)
        texts, audio = asyncio.Queue(), asyncio.Queue()
        for text in ("别担心。我在。", "", "你好呀。", None):
            texts.put_nowait(text)
        await asyncio.wait_for(self.provider.get_audio_stream(texts, audio), timeout=1)
        self.assertEqual(self.provider.streamed, ["别担心。<#0.3#>我在。", "你好呀。"])
        self.assertEqual(self.context.llm_generate.await_count, 2)
        self.assertIsNone(audio.get_nowait())

    async def test_bilingual_stream_combines_translation_and_pauses(self):
        self.plugin.config["bilingual_tts"] = True
        self.provider.streaming = True
        self.reply(json.dumps({"translation": "Hello, world.", "speech": "Hello,<#0.3#> world."}))
        self.plugin._wrap_provider(self.provider)
        texts, audio = asyncio.Queue(), asyncio.Queue()
        texts.put_nowait("你好，世界。")
        texts.put_nowait(None)
        await asyncio.wait_for(self.provider.get_audio_stream(texts, audio), timeout=1)
        self.assertEqual(self.provider.streamed, ["Hello,<#0.3#> world."])
        self.context.llm_generate.assert_awaited_once()
        self.assertIsNone(audio.get_nowait())


if __name__ == "__main__":
    unittest.main()
