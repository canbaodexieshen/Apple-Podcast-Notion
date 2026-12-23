import unittest
from pathlib import Path
from unittest.mock import Mock,patch
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import sync
import ai_state


def page(**values):
    return {'id':'p','properties':{name:{'type':'rich_text','rich_text':sync.rich(value)} for name,value in values.items()}}


class AIStateTests(unittest.TestCase):
    @patch.dict('os.environ',{'SILICONFLOW_API_KEY':'a','DEEPSEEK_API_KEY':'b','AI_MAX_EPISODES':'1'})
    @patch('sync.deepseek',side_effect=ValueError('invalid outline'))
    @patch('sync.transcribe',return_value='保存的逐字稿')
    def test_map_failure_retains_transcribed_status_and_checkpoint(self,transcribe,deepseek):
        n=Mock()
        row={'id':'1','attributes':{'assetUrl':'https://publisher/audio'}}
        self.assertEqual(sync.run_ai(n,[(page(),row)]),1)
        updates=[call.args[2]['properties'] for call in n.call.call_args_list]
        self.assertTrue(updates[0]['转写指纹']['rich_text'])
        self.assertEqual(updates[-1]['AI状态']['status']['name'],'已转写')
        self.assertIn('deepseek_outline',sync.text_value({'properties':updates[-1]},'AI错误'))
    def test_backfill_classifies_checkpoints_and_old_errors(self):
        for values,expected in [({},'待处理'),({'转写指纹':'t'},'已转写'),
                ({'转写指纹':'t','脑图指纹':'m'},'已完成'),
                ({'AI状态旧记录':'音源受限，未转写：403'},'下载失败')]:
            self.assertEqual(ai_state.inferred_state(page(**values)),expected)
    def test_native_status_and_error_text_are_separate(self):
        n=Mock();ai_state.set_state(n,'p','下载失败','source HTTP 403')
        fields=n.call.call_args.args[2]['properties']
        self.assertEqual(fields['AI状态'],{'status':{'name':'下载失败'}})
        self.assertEqual(sync.text_value({'properties':fields},'AI错误'),'source HTTP 403')
    def test_native_status_is_not_parsed_as_rich_text(self):
        self.assertEqual(sync.text_value({'properties':{'AI状态':{'type':'status','status':{'name':'待处理'}}}},'AI状态'),'')


class NewOutlineTests(unittest.TestCase):
    @patch('sync.requests.post')
    def test_fenced_markdown_lists_and_paragraphs_keep_all_points(self,post):
        raw='```markdown\n# 总结\n## 分支\n- 事实一\n  - 细节一\n  - 细节二\n- 事实二\n\n## 第二分支\n段落中的事实\n同段的补充\n```'
        expected='# 总结\n## 分支\n### 事实一\n#### 细节一\n#### 细节二\n### 事实二\n## 第二分支\n### 段落中的事实 同段的补充'
        post.return_value=Mock(ok=True,json=lambda:{'choices':[{'finish_reason':'stop','message':{'content':raw}}]})
        self.assertEqual(sync.deepseek('逐字稿','key'),expected)
        self.assertEqual(post.call_count,1)
    def test_normalization_folds_level_five_losslessly_and_rejects_preamble(self):
        for raw in ('# 总结\n## 分支\n- 要点\n  - 细节\n    - 深度补充',
                '# 总结\n## 分支\n### 要点\n#### 细节\n##### 深度补充'):
            with self.subTest(raw=raw):
                normalized=sync.normalize_new_outline(raw)
                sync.validate_new_outline(normalized)
                self.assertIn('#### 深度补充',normalized)
        for bad in ('开场说明\n# 总结\n## 分支\n### 要点',
                '```markdown\n# 总结\n## 分支\n### 要点'):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                sync.validate_new_outline(sync.normalize_new_outline(bad))
    def test_level_four_paragraphs_and_list_continuations_are_preserved(self):
        raw='# 总结\n## 分支\n### 要点\n#### 细节\n细节补充\n\n## 另一分支\n1. 事实\n   事实续行'
        result=sync.normalize_new_outline(raw)
        sync.validate_new_outline(result)
        self.assertIn('#### 细节 细节补充',result)
        self.assertIn('### 事实 事实续行',result)
    @patch('sync.requests.post')
    def test_large_outline_is_preserved_without_format_retry(self,post):
        outline='# 总结\n## 分支\n'+'\n'.join(f'### 事实{i}' for i in range(100))
        post.return_value=Mock(ok=True,json=lambda:{'choices':[{'finish_reason':'stop','message':{'content':outline}}]})
        self.assertEqual(sync.deepseek('逐字稿','key'),outline)
        self.assertEqual(post.call_count,1)
        self.assertIn('事实99',sync.mermaid(outline))
    def test_accepts_three_and_four_levels(self):
        for outline in ('# 总结\n## 分支\n### 具体事实','# 总结\n## 分支\n### 事实\n#### 细节'):
            sync.validate_new_outline(outline)
    def test_rejects_shallow_deep_and_skipped_levels(self):
        for outline in ('# 总结\n## 分支','# 总结\n## 分支\n### 事实\n#### 细节\n##### 太深',
                '# 总结\n### 跳级','# 总结\n## 一\n### 事实\n## 未展开分支'):
            with self.subTest(outline=outline),self.assertRaises(ValueError):sync.validate_new_outline(outline)
    @patch('sync.requests.post')
    def test_one_completed_output_format_correction_is_bounded(self,post):
        def response(text):return Mock(ok=True,json=lambda:{'choices':[{'finish_reason':'stop','message':{'content':text}}]})
        post.side_effect=[response('# 总结\n## 太浅'),response('# 总结\n## 分支\n### 事实')]
        self.assertEqual(sync.deepseek('逐字稿','key'),'# 总结\n## 分支\n### 事实')
        self.assertEqual(post.call_count,2)
        self.assertIn('<outline_to_correct>\n# 总结\n## 太浅',post.call_args.kwargs['json']['messages'][1]['content'])
        post.side_effect=[response('# 总结\n## 太浅'),response('# 总结\n## 仍浅')]
        with self.assertRaises(ValueError):sync.deepseek('逐字稿','key')
        self.assertEqual(post.call_count,4)
    @patch.dict('os.environ',{'SILICONFLOW_API_KEY':'a','DEEPSEEK_API_KEY':'b','AI_MAX_EPISODES':'3'})
    @patch('sync.deepseek')
    @patch('sync.transcribe')
    def test_completed_legacy_map_is_not_regenerated_for_new_depth_rule(self,transcribe,deepseek):
        import hashlib
        row={'id':'1','attributes':{'assetUrl':'https://publisher/audio'}}
        tx=hashlib.sha256(('1|'+row['attributes']['assetUrl']).encode()).hexdigest()
        model=sync.os.getenv('DEEPSEEK_MODEL','deepseek-flash')
        mapping=hashlib.sha256((tx+'|'+model+'|v1').encode()).hexdigest()
        self.assertEqual(sync.run_ai(None,[(page(**{'转写指纹':tx,'脑图指纹':mapping}),row)]),0)
        deepseek.assert_not_called();transcribe.assert_not_called()


class WorkflowBoundaryTests(unittest.TestCase):
    def test_only_production_workflows_remain(self):
        root=Path(__file__).resolve().parents[1]/'.github/workflows'
        self.assertEqual({p.name for p in root.glob('*.yml')},{'sync.yml','ai.yml','pages.yml'})
        basic=(root/'sync.yml').read_text(encoding='utf-8')
        ai=(root/'ai.yml').read_text(encoding='utf-8')
        self.assertNotIn('SILICONFLOW_API_KEY',basic)
        self.assertNotIn('APPLE_BEARER_TOKEN',ai)
        self.assertIn("workflow_run.event == 'schedule'",ai)
        self.assertIn("cron: '0 17 * * *'",basic)
        for source in (basic,ai):
            self.assertNotIn('check_only',source);self.assertNotIn('skip_ai',source)


class AudioFallbackAndRetryTests(unittest.TestCase):
    @patch('sync.requests.get')
    def test_plan_a_rotates_user_agent_on_403_and_never_sends_credentials(self, get):
        from unittest.mock import MagicMock
        import tempfile
        denied = MagicMock(ok=False, status_code=403, url='https://podcast.xmcdn.com/a.m4a', headers={})
        denied.__enter__.return_value = denied
        ok = MagicMock(ok=True, status_code=200)
        ok.__enter__.return_value = ok
        ok.iter_content.return_value = [b'audio-bytes']
        get.side_effect = [denied, ok]
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / 'a.audio'
            sync.download_audio('https://podcast.xmcdn.com/a.m4a', target)
            self.assertEqual(target.read_bytes(), b'audio-bytes')
        self.assertEqual(get.call_count, 2)
        first_ua = get.call_args_list[0].kwargs['headers']['User-Agent']
        second_ua = get.call_args_list[1].kwargs['headers']['User-Agent']
        self.assertIn('AppleCoreMedia', first_ua)
        self.assertNotEqual(first_ua, second_ua)
        for call in get.call_args_list:
            self.assertNotIn('Authorization', call.kwargs.get('headers', {}))

    @patch.dict('os.environ', {'SILICONFLOW_API_KEY': 'a', 'DEEPSEEK_API_KEY': '', 'AI_MAX_EPISODES': '2'})
    @patch('audio_fallback.resolve_xiaoyuzhou_audio', return_value=('https://media.xyzcdn.net/ep.m4a', ''))
    @patch('sync.transcribe')
    def test_plan_b_recovers_after_plan_a_fails(self, transcribe, resolve):
        transcribe.side_effect = [sync.AudioUnavailable('audio_download: HTTP 403, host=podcast.xmcdn.com'), '兜底逐字稿']
        n = Mock()
        row = {'id': '1', 'attributes': {'assetUrl': 'https://podcast.xmcdn.com/a.m4a', 'name': '测试单集'}}
        self.assertEqual(sync.run_ai(n, [(page(), row)]), 0)
        self.assertEqual(transcribe.call_count, 2)
        self.assertEqual(transcribe.call_args_list[1].args[0], 'https://media.xyzcdn.net/ep.m4a')
        self.assertEqual(n._last_ai_stats, {'used': 1, 'blocked': 0, 'failures': 0})

    @patch.dict('os.environ', {'SILICONFLOW_API_KEY': 'a', 'DEEPSEEK_API_KEY': 'b', 'AI_MAX_EPISODES': '2'})
    @patch('audio_fallback.resolve_xiaoyuzhou_audio', return_value=(None, '未配置小宇宙节目映射'))
    @patch('sync.deepseek', return_value='# 总结\n## 分支\n### 细节')
    @patch('sync.transcribe')
    def test_plan_b_failure_processes_all_episodes_then_reports_blocked(self, transcribe, deepseek, resolve):
        import process_ai
        transcribe.side_effect = [sync.AudioUnavailable('audio_download: HTTP 403, host=podcast.xmcdn.com'), '正常逐字稿']
        n = Mock()
        p1 = {'id': 'p1', 'properties': {'Eid': {'type': 'rich_text', 'rich_text': sync.rich('apple:1')},
              '音频': {'type': 'rich_text', 'rich_text': sync.rich('https://podcast.xmcdn.com/1.m4a')},
              '标题': {'type': 'title', 'title': sync.rich('受限单集')}}}
        p2 = {'id': 'p2', 'properties': {'Eid': {'type': 'rich_text', 'rich_text': sync.rich('apple:2')},
              '音频': {'type': 'rich_text', 'rich_text': sync.rich('https://example.com/2.m4a')},
              '标题': {'type': 'title', 'title': sync.rich('正常单集')}}}
        n.index.return_value = {'apple:1': p1, 'apple:2': p2}
        with patch('process_ai.Notion', return_value=n), patch('sys.argv', ['process_ai.py']):
            with self.assertRaisesRegex(RuntimeError, '1 audio unavailable after Plan A & B'):
                process_ai.main()
        # Both episodes were processed before reporting error at the end.
        self.assertEqual(transcribe.call_count, 2)
        self.assertEqual(n._last_ai_stats['blocked'], 1)
        self.assertEqual(n._last_ai_stats['used'], 1)
        states = [c.args[2]['properties']['AI状态']['status']['name'] for c in n.call.call_args_list]
        errors = [sync.text_value({'properties': c.args[2]['properties']}, 'AI错误') for c in n.call.call_args_list]
        self.assertIn('下载失败', states)
        self.assertIn('已完成', states)
        self.assertTrue(any('方案A失败' in e and '方案B兜底' in e for e in errors))

    def test_xiaoyuzhou_episode_matcher_checks_title_and_duration(self):
        import audio_fallback
        candidates = [
            {'title': '咖啡豆｜驾校纷纷降价招生，为何等不来更多学员？', 'duration': 900,
             'enclosure': {'url': 'https://media.xyzcdn.net/correct.m4a'}},
            {'title': '完全无关的单集', 'duration': 900,
             'enclosure': {'url': 'https://media.xyzcdn.net/wrong.m4a'}},
        ]
        self.assertEqual(
            audio_fallback.match_episode('咖啡豆｜驾校纷纷降价招生，为何等不来更多学员？', 910, candidates),
            'https://media.xyzcdn.net/correct.m4a',
        )
        # Duration mismatch (>10% and >60s) must be rejected to prevent wrong audio.
        self.assertIsNone(
            audio_fallback.match_episode('咖啡豆｜驾校纷纷降价招生，为何等不来更多学员？', 3600, candidates)
        )


class TokenBudgetAndBackfillTests(unittest.TestCase):
    def test_dynamic_deepseek_budgets_scale_by_transcript_length(self):
        self.assertEqual(sync.deepseek_budgets(4000), (2000, 3000))
        self.assertEqual(sync.deepseek_budgets(10000), (3000, 4500))
        self.assertEqual(sync.deepseek_budgets(25000), (4000, 6000))
        self.assertEqual(sync.deepseek_budgets(35000), (5000, 7500))

    @patch('sync.requests.post')
    def test_long_podcast_under_48k_runs_single_pass(self, post):
        post.return_value = Mock(ok=True, json=lambda: {
            'choices': [{'finish_reason': 'stop', 'message': {'content': '# 总结\n## 分支\n### 事实'}}]
        })
        sync.deepseek('字' * 35000, 'key')
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.kwargs['json']['max_tokens'], 5000)

    @patch('sync.requests.post')
    def test_ultra_long_podcast_over_48k_uses_25k_chunks_with_3000_5000_budget(self, post):
        post.side_effect = [
            Mock(ok=True, json=lambda: {'choices': [{'finish_reason': 'stop', 'message': {'content': '要点1'}}]}),
            Mock(ok=True, json=lambda: {'choices': [{'finish_reason': 'stop', 'message': {'content': '要点2'}}]}),
            Mock(ok=True, json=lambda: {'choices': [{'finish_reason': 'stop', 'message': {'content': '要点3'}}]}),
            Mock(ok=True, json=lambda: {'choices': [{'finish_reason': 'stop', 'message': {'content': '# 总结\n## 分支\n### 事实'}}]}),
        ]
        sync.deepseek('字' * 55000, 'key')
        self.assertEqual(post.call_count, 4)
        self.assertEqual([c.kwargs['json']['max_tokens'] for c in post.call_args_list[:3]], [3000, 3000, 3000])
        self.assertEqual(post.call_args_list[3].kwargs['json']['max_tokens'], 5000)

    @patch('sync.requests.post')
    def test_format_correction_does_not_resend_full_transcript(self, post):
        def resp(text):
            return Mock(ok=True, json=lambda: {'choices': [{'finish_reason': 'stop', 'message': {'content': text}}]})
        post.side_effect = [resp('# 总结\n## 太浅'), resp('# 总结\n## 分支\n### 事实')]
        sync.deepseek('非常长的原始逐字稿内容UNIQUE_MARKER', 'key')
        self.assertEqual(post.call_count, 2)
        retry_user_content = post.call_args_list[1].kwargs['json']['messages'][1]['content']
        self.assertNotIn('UNIQUE_MARKER', retry_user_content)
        self.assertIn('<outline_to_correct>', retry_user_content)

    def test_since_date_prefers_recent_listened_then_falls_back_to_release_date(self):
        import process_ai
        def ep(eid, listened='', released=''):
            props = {}
            if listened:
                props['最近收听时间'] = {'type': 'date', 'date': {'start': listened}}
            if released:
                props['发布时间'] = {'type': 'date', 'date': {'start': released}}
            return {'id': eid, 'properties': props}
        pages = [
            ep('listened_new', listened='2026-09-15T10:00:00Z', released='2026-01-01T00:00:00Z'),
            ep('listened_old', listened='2026-08-20T10:00:00Z', released='2026-10-01T00:00:00Z'),
            ep('released_new_only', released='2026-09-01T00:00:00Z'),
            ep('released_old_only', released='2026-08-31T23:59:59Z'),
            ep('no_dates'),
        ]
        matched = process_ai.filter_pages_by_since(pages, '2026-09-01')
        self.assertEqual([p['id'] for p in matched], ['listened_new', 'released_new_only'])
        with self.assertRaises(ValueError):
            process_ai.filter_pages_by_since(pages, '2026/09/01')


class TimestampedTranscriptTests(unittest.TestCase):
    def test_silence_split_picks_natural_pauses_and_respects_hard_cap(self):
        # 5-minute clip with natural silences near 72s, 148s, 226s.
        splits = sync.choose_split_points(300.0, [20.0, 72.4, 110.0, 148.2, 226.0, 290.0])
        self.assertEqual(splits, [72.4, 148.2, 226.0])
        # No silences at all -> falls back to hard cap at 180s.
        self.assertEqual(sync.choose_split_points(400.0, []), [180.0, 360.0])
        # Short clip <= 105s -> single segment, no splits.
        self.assertEqual(sync.choose_split_points(90.0, [45.0]), [])

    def test_format_timestamp_mmss_and_hhmmss(self):
        self.assertEqual(sync.format_timestamp(0), '[00:00]')
        self.assertEqual(sync.format_timestamp(74.4), '[01:14]')
        self.assertEqual(sync.format_timestamp(3665), '[01:01:05]')

    @patch('sync.requests.post')
    @patch('sync.segment_audio')
    @patch('sync.download_audio')
    def test_transcribe_prefixes_timestamps_and_keeps_emojis(self, download, segment, post):
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            p0 = folder / 'part-0000.wav'
            p1 = folder / 'part-0001.wav'
            p0.write_bytes(b'RIFF0')
            p1.write_bytes(b'RIFF1')
            segment.return_value = [(0.0, p0), (74.0, p1)]
            post.side_effect = [
                Mock(ok=True, json=lambda: {'text': '🎼用声音碰撞世界，生动活泼。'}),
                Mock(ok=True, json=lambda: {'text': '第二段内容。'}),
            ]
            result = sync.transcribe('https://publisher.example/audio', 'key', folder)
        self.assertEqual(result, '[00:00] 🎼用声音碰撞世界，生动活泼。\n\n[01:14] 第二段内容。')

    def test_transcript_blocks_attach_apple_timestamp_links_and_preserve_emojis(self):
        import presentation
        ep_url = 'https://podcasts.apple.com/cn/podcast/show/id1573189055?i=1000647526227'
        content = '[00:00] 🎼用声音碰撞世界。\n\n[01:14] 第二段内容。\n\n[01:01:05] 第三段内容。'
        blocks = presentation.transcript_blocks(content, ep_url)
        self.assertEqual(len(blocks), 3)
        self.assertEqual(blocks[0]['paragraph']['rich_text'][0]['text']['content'], '[00:00]')
        self.assertEqual(blocks[0]['paragraph']['rich_text'][0]['text']['link']['url'], ep_url + '&r=0')
        self.assertIn('🎼用声音碰撞世界。', presentation.plain(blocks[0]))
        self.assertEqual(blocks[1]['paragraph']['rich_text'][0]['text']['link']['url'], ep_url + '&r=74')
        self.assertEqual(blocks[2]['paragraph']['rich_text'][0]['text']['link']['url'], ep_url + '&r=3665')
        # Without episode URL, degrades cleanly to plain text timestamp paragraphs.
        plain_blocks = presentation.transcript_blocks(content, '')
        self.assertEqual(len(plain_blocks), 3)
        self.assertNotIn('link', plain_blocks[0]['paragraph']['rich_text'][0]['text'])

    def test_replace_tab_batches_more_than_100_transcript_blocks(self):
        import presentation
        from test_presentation import MemoryNotion
        n = MemoryNotion()
        tab = n.add('root', {'type': 'paragraph', 'paragraph': {'rich_text': sync.rich('语音转文字')}})
        blocks = [presentation.text_block(f'[{i // 60:02d}:{i % 60:02d}] 第{i}段') for i in range(125)]
        with patch.object(n, 'call', wraps=n.call) as call:
            presentation.replace_tab(n, tab, blocks)
        appends = [c for c in call.call_args_list if c.args[:2] == ('PATCH', f"blocks/{tab['id']}/children")]
        self.assertEqual([len(c.args[2]['children']) for c in appends], [100, 25])
        self.assertEqual(len(n.contents[tab['id']]), 125)

    @patch('sync.requests.post')
    def test_deepseek_requests_level2_timestamps_only_when_transcript_has_timestamps(self, post):
        post.return_value = Mock(ok=True, json=lambda: {
            'choices': [{'finish_reason': 'stop', 'message': {'content': '# 总结\n## [01:14] 主题\n### 要点'}}]
        })
        sync.deepseek('[00:00] 开场\n\n[01:14] 主题内容', 'key')
        sys_msg_ts = post.call_args_list[0].kwargs['json']['messages'][0]['content']
        self.assertIn('仅在每个##二级主题前标注', sys_msg_ts)
        sync.deepseek('无时间戳的老逐字稿', 'key')
        sys_msg_plain = post.call_args_list[1].kwargs['json']['messages'][0]['content']
        self.assertNotIn('仅在每个##二级主题前标注', sys_msg_plain)

    def test_mindmap_outline_links_timestamps_only_on_level2_headings(self):
        import mindmap_library as lib
        import presentation
        from test_presentation import MemoryNotion
        n = MemoryNotion()
        diagram = n.add('root', {'type': 'heading_2', 'heading_2': {'rich_text': sync.rich('脑图'), 'is_toggleable': True}})
        ep_url = 'https://podcasts.apple.com/cn/podcast/show/id1573189055?i=1000647526227'
        outline = '# 资讯早7点\n## [02:15] 国内财经与政策\n### [02:15] 个税专项附加扣除确认启动'
        title, nodes = lib.outline_tree(outline)
        lib.ensure_plain_outline(n, 'root', diagram, title, nodes, episode_url=ep_url)
        blocks = n.contents['root']
        self.assertEqual([presentation.plain(b) for b in blocks],
                         ['脑图', '资讯早7点', '[02:15] 国内财经与政策', '[02:15] 个税专项附加扣除确认启动'])
        h2_runs = blocks[2]['heading_2']['rich_text']
        self.assertEqual(h2_runs[0]['text']['content'], '[02:15]')
        self.assertEqual(h2_runs[0]['text']['link']['url'], ep_url + '&r=135')
        # Level 3 headings are never turned into timestamp links.
        h3_runs = blocks[3]['heading_3']['rich_text']
        self.assertNotIn('link', h3_runs[0]['text'])


if __name__=='__main__':unittest.main()
