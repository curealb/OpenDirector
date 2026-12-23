
import pytest
from types import SimpleNamespace

from opendirector.agent.decision_models import AnswerItemInput, QuestionItemModel, normalize_answers
from opendirector.domain.creation.validation import ContractError
from opendirector.domain.projects import ProjectError
from opendirector_api.localization import (
    localized_error,
    localized_error_for_language,
    localized_pipeline_issue,
    wants_english,
)


pytestmark = pytest.mark.cpu


def request(language: str):
    return SimpleNamespace(headers={"accept-language": language})


def test_harness_admission_error_keeps_reverification_in_both_languages():
    original = 'Harness 环境已变化，请在设置中重新验证。'
    issue = ContractError.from_error(ProjectError(original, 409, code='harness_settings_changed')).issue
    assert issue.code == 'harness_settings_changed'
    assert localized_error(request('zh-CN'), chinese=issue.message, status=422, code=issue.code) == original
    english = localized_error(request('en-US'), chinese=issue.message, status=422, code=issue.code)
    assert 'Verify' in english and 'Settings' in english


@pytest.mark.parametrize('code', ['generation_submission_unknown', 'pipeline_submission_unknown'])
def test_pipeline_unknown_submission_can_switch_languages(code):
    chinese = '原任务是否已提交尚不明确，请先核对该任务。'
    english = 'The previous submission may still have completed. Check the original job before generating again.'
    issue = {'code': code, 'message': chinese}
    messages = {'zh-CN': chinese, 'en-US': english}
    for language in ('en-US', 'zh-CN', 'en-US'):
        assert localized_pipeline_issue(language, issue) == {
            'code': code, 'message': messages[language], 'localizedMessages': messages,
        }


def test_observation_errors_are_localized_by_code():
    from opendirector.domain.memory_errors import OBSERVATION_MESSAGES

    for code, (chinese, english) in OBSERVATION_MESSAGES.items():
        assert localized_error(request('zh-CN'), chinese=chinese, status=409, code=code) == chinese
        assert localized_error(request('en-US'), chinese=chinese, status=409, code=code) == english
        assert localized_error(request('en-US'), chinese='任意中文错误', status=409, code=code) == english


def test_decision_errors_are_localized_by_code():
    for code, chinese, english in [
        ('ask_mode_runtime_unsupported', '当前 Agent 运行时暂不支持询问模式。',
         'This Agent runtime does not support Ask mode. Choose a runtime that supports Ask mode.'),
        ('task_conversation_changed', '请切回任务所属对话后再继续。',
         'Switch back to the conversation that owns this task before continuing.'),
        ('task_waiting_input', '当前任务已有待回答的问题，请等待用户回答后再继续。',
         'This task already has an unanswered question. Wait for the answer before continuing.'),
        ('decision_answer_conflict', '该问题已在其他页面提交了不同答案，已展示当前保存的结果。',
         'A different answer was already submitted for this question. Review the saved answer before continuing.'),
        ('decision_version_invalidated', '该问题已失效。请查看当前任务状态后再继续。',
         'This question is no longer valid. Check the current task status before continuing.'),
        ('plan_revision_stale', '计划版本已变更，请按最新版本调整。',
         'This turn or plan revision is no longer current. Check the current task status before continuing.'),
        ('plan_revision_stale', '此回合已无权更新任务，请查看当前任务状态。',
         'This turn or plan revision is no longer current. Check the current task status before continuing.'),
        ('plan_confirmation_required', '当前计划不能调整。',
         'Check the current plan status and complete any required confirmation before continuing.'),
        ('plan_step_reexecution_required', '修订可能重做已执行的写入。请先确认要沿用或重做的步骤。',
         'This revision may repeat a write. Confirm which executed steps to keep or run again before revising the plan.'),
        ('continuation_status_unknown', '原操作状态待核对，暂不能执行新版计划。',
         'Verify the status of the previous operation before running a revised plan.'),
    ]:
        assert localized_error(request('zh-CN'), chinese=chinese, status=409, code=code) == chinese
        assert localized_error(request('en-US'), chinese=chinese, status=409, code=code) == english


def test_execution_errors_are_localized_by_code():
    for status, code, chinese, english in [
        (409, 'decision_not_answered', '当前问题尚未保存答案，无法接续。',
         'Submit an answer to this question before resuming the task.'),
        (409, 'plan_missing', '当前任务尚无可确认的计划版本。',
         'The task has no plan to confirm. Save the plan first.'),
        (422, 'plan_step_kind_mismatch', '只有检查步骤可以登记检查结果。',
         'Only inspection steps can record an inspection result.'),
        (409, 'continuation_resume_failed', '接续启动失败。',
         'The assistant could not start the continuation. Retry using the saved answer.'),
        (409, 'continuation_plan_missing', '接续没有保存新版计划。',
         'The assistant did not save an updated plan. Retry using the saved answer.'),
    ]:
        assert localized_error(request('zh-CN'), chinese=chinese, status=status, code=code) == chinese
        assert localized_error(request('en-US'), chinese=chinese, status=status, code=code) == english


def test_blank_custom_answer_validation_is_localized():
    question = QuestionItemModel(
        id='duration', question='How long?',
        options=[{'id': '8s', 'label': '8 seconds', 'impact': 'Standard pace'}],
    )
    with pytest.raises(ProjectError) as caught:
        normalize_answers([question.model_dump()], [
            AnswerItemInput(questionId=question.id, source='custom', customText=' '),
        ])
    error = caught.value
    assert (error.status, error.code) == (422, 'decision_answer_invalid')
    assert localized_error(request('zh-CN'), chinese=str(error), status=error.status, code=error.code) == '自定义回答不能为空。'
    assert localized_error(request('en-US'), chinese=str(error), status=error.status, code=error.code) == (
        'Answer every required question and submit at most one answer per current question. '
        'Choose from the available options or enter nonblank custom text.'
    )


def test_capability_messages_preserve_the_specific_input_failure():
    cases = [
        ('capability_unavailable', '该模型不支持文字回复。', 'This model does not support text replies.'),
        ('capability_unavailable', '请添加图片。', 'Add images.'),
        ('capability_unavailable', '服务未开放图片编辑。', 'The service has not enabled image editing.'),
        ('image_input_count', '最多支持 4 张图片，当前为 5 张。', 'Up to 4 images; 5 added.'),
        ('tool_source_count', '该工具需要 2 张来源图片。', 'This tool requires 2 source images.'),
        ('image_input_mask', '选区与图片的尺寸不一致。', 'The selection and image dimensions must match.'),
    ]
    for code, chinese, english in cases:
        assert localized_error(request('en-US'), chinese=chinese, status=422, code=code) == english
        assert localized_error(request('zh-CN'), chinese=chinese, status=422, code=code) == chinese


def test_model_list_failure_keeps_status_url_and_cause() -> None:
    chinese = '读取模型列表失败（HTTP 401，GET https://api.minimax.cn/v1/models）：密钥无效、已过期或无权访问该地址；未修改配置。'
    english = localized_error_for_language(
        'en-US', chinese=chinese, status=400, code='model_list_http_error'
    )
    assert english == (
        'Could not load the model list (HTTP 401, GET https://api.minimax.cn/v1/models): '
        'the key is invalid, expired, or not allowed for this address. Nothing was changed.'
    )
    assert localized_error_for_language(
        'zh-CN', chinese=chinese, status=400, code='model_list_http_error'
    ) == chinese
    missing_endpoint = localized_error_for_language(
        'en-US',
        chinese='读取模型列表失败（HTTP 404，GET https://api.example/v1/models）：该地址没有 /models 接口；未修改配置。',
        status=400,
        code='model_list_http_error',
    )
    assert 'no /models endpoint' in missing_endpoint


def test_a_side_artifact_is_refused_in_the_interface_language():
    check_a_side_artifact_is_refused_in_the_interface_language()
    check_a_video_reference_is_refused_in_the_interface_language()
    check_a_delete_in_flight_is_reported_in_the_interface_language()


def check_a_side_artifact_is_refused_in_the_interface_language():
    for code, chinese, english in [
        ('result_not_adoptable', '附加产物（音轨、字幕）不能替代主结果采用。',
         'A side artifact such as an audio track or subtitle cannot replace the adopted result. '
         'Generate again or adopt the primary output.'),
        ('result_not_rejectable', '附加产物（音轨、字幕）不能单独否决。',
         'A side artifact (audio track or subtitle) cannot be rejected on its own.'),
    ]:
        assert localized_error(request('en-US'), chinese=chinese, status=422, code=code) == english
        assert localized_error(request('zh-CN'), chinese=chinese, status=422, code=code) == chinese


def check_a_video_reference_is_refused_in_the_interface_language():
    for code, chinese, english in [
        ('audio_reference_video', '参考视频需为 MP4 或 MOV，时长 4 秒至 6 分钟。',
         'A video reference must be MP4 or MOV, 4 seconds to 6 minutes.'),
        ('audio_dubbing_video', '翻配视频需为 MP4，时长 4 秒至 6 分钟。',
         'A dubbing source must be an MP4 clip of 4 seconds to 6 minutes.'),
        ('audio_dubbing_source', '翻配需要引用一段视频。',
         'Dubbing needs a connected video or a public video link Ark can fetch.'),
        ('audio_video_source', '公开视频链接只用于 Seed Audio。',
         'A public video link is only supported by Seed Audio.'),
        ('audio_video_link_duration', '视频链接需为 4 秒至 6 分钟的视频。',
         'The video link must point to a 4-second to 6-minute video.'),
        ('audio_separation_video', '分轨只接收一段音频，不支持视频。',
         'Track separation takes one audio input and no video.'),
    ]:
        assert localized_error(request('en-US'), chinese=chinese, status=422, code=code) == english
        assert localized_error(request('zh-CN'), chinese=chinese, status=422, code=code) == chinese


def test_seed_audio_storage_errors_have_english_copy():
    check_seed_audio_storage_errors_have_english_copy()
    check_matting_error_codes_remain_localized_when_backend_copy_changes()
    check_structure_reference_error_codes_have_english_copy()
    check_blockout_error_codes_have_english_copy()


def check_seed_audio_storage_errors_have_english_copy():
    for code, expected in [
        ('seed_audio_storage', 'Configure the model account object storage'),
        ('seed_audio_storage_rejected', 'Object storage rejected the upload'),
        ('seed_audio_storage_timeout', 'upload timed out'),
        ('seed_audio_storage_unreachable', 'could not be reached'),
    ]:
        assert expected in localized_error(request('en-US'), chinese='更新后的中文', status=502, code=code)
        assert localized_error(request('zh-CN'), chinese='更新后的中文', status=502, code=code) == '更新后的中文'


def test_accept_language_uses_the_primary_language() -> None:
    assert wants_english(request("zh-CN,zh;q=0.9")) is False
    assert wants_english(request("zh-Hant")) is False
    assert wants_english(request("en-US,en;q=0.9")) is True
    assert wants_english(request("ja-JP")) is True
    assert wants_english(request("")) is False


def check_matting_error_codes_remain_localized_when_backend_copy_changes() -> None:
    for code, expected in [
        ('tool_concept_translation', 'short English subject description'),
        ('tool_no_video_match', 'not found in the video'),
    ]:
        assert expected in localized_error(request('en-US'), chinese='更新后的中文', status=422, code=code)
        assert localized_error(request('zh-CN'), chinese='更新后的中文', status=422, code=code) == '更新后的中文'


def check_structure_reference_error_codes_have_english_copy() -> None:
    for code, expected in [
        ('tool_structure_reference_duration', 'no longer than 30 seconds'),
        ('tool_structure_reference_frames', 'at most 2048 frames'),
        ('tool_structure_reference_misaligned', 'different number of frames than the video'),
    ]:
        assert expected in localized_error(request('en-US'), chinese='更新后的中文', status=422, code=code)
        assert localized_error(request('zh-CN'), chinese='更新后的中文', status=422, code=code) == '更新后的中文'


def check_blockout_error_codes_have_english_copy() -> None:
    for code, expected in [
        ('tool_blockout_duration', 'no longer than 30 seconds'),
        ('tool_blockout_frames', 'at most 2048 frames'),
        ('tool_blockout_misaligned', 'cannot be aligned'),
        ('tool_blockout_people', 'at most 8,192 person-frames'),
    ]:
        assert expected in localized_error(request('en-US'), chinese='更新后的中文', status=422, code=code)
        assert localized_error(request('zh-CN'), chinese='更新后的中文', status=422, code=code) == '更新后的中文'


def test_chinese_and_english_messages_do_not_mix() -> None:
    assert (
        localized_error(
            request("zh-CN"), chinese="项目存储正忙", status=409, code="storage_busy"
        )
        == "项目存储正忙"
    )
    assert (
        localized_error(
            request("en-US"), chinese="项目存储正忙", status=409, code="storage_busy"
        )
        == "Project storage is busy. Try again shortly."
    )


def test_specific_code_wins_and_generic_code_falls_back_to_status():
    check_specific_code_wins_and_generic_code_falls_back_to_status()
    check_size_and_timeout_statuses_are_more_specific_than_generic_codes()


def check_specific_code_wins_and_generic_code_falls_back_to_status() -> None:
    assert localized_error(
        request("en-US"), chinese="中文", status=422, code="invalid_input"
    ).startswith("The request is invalid")
    assert (
        localized_error(
            request("en-US"), chinese="中文", status=502, code="operation_rejected"
        )
        == "The upstream service failed. Check its configuration and try again."
    )
    assert (
        localized_error(request("en-US"), chinese="中文", status=404, code="unknown")
        == "The requested item no longer exists."
    )


def check_size_and_timeout_statuses_are_more_specific_than_generic_codes() -> None:
    assert (
        localized_error(
            request("en-US"), chinese="中文", status=413, code="invalid_input"
        )
        == "The file or request is too large."
    )
    assert (
        localized_error(
            request("en-US"), chinese="中文", status=504, code="operation_rejected"
        )
        == "The upstream service timed out. Check the service and try again."
    )


def test_command_conflict_and_missing_receipt_localize_in_both_languages() -> None:
    en_conflict = localized_error(request("en-US"), chinese="工具调用标识被用于不同输入。", status=409, code="command_conflict")
    assert "operation ID" in en_conflict and "original receipt" in en_conflict
    assert localized_error(request("zh-CN"), chinese="工具调用标识被用于不同输入。", status=409, code="command_conflict") == "工具调用标识被用于不同输入。"
    en_dup_project = localized_error(request("en-US"), chinese="该工程标识已经使用。", status=409, code="command_conflict")
    assert en_dup_project == "This project ID is already in use."
    assert localized_error(request("zh-CN"), chinese="该工程标识已经使用。", status=409, code="command_conflict") == "该工程标识已经使用。"
    en_missing = localized_error(request("en-US"), chinese="没有该命令的已提交回执。", status=404, code="missing_receipt")
    assert "No committed receipt" in en_missing
    assert localized_error(request("zh-CN"), chinese="没有该命令的已提交回执。", status=404, code="missing_receipt") == "没有该命令的已提交回执。"


def check_a_delete_in_flight_is_reported_in_the_interface_language() -> None:
    chinese = '这条对话正在删除，请稍后重试。'
    assert localized_error(request('zh-CN'), chinese=chinese, status=409) == chinese
    assert (
        localized_error(request('en-US'), chinese=chinese, status=409)
        == 'This conversation is being deleted. Try again in a moment.'
    )
    generating = '对话正在生成，请稍后重试。'
    assert localized_error(request('zh-CN'), chinese=generating, status=409) == generating
    assert (
        localized_error(request('en-US'), chinese=generating, status=409)
        == 'This conversation is still generating. Try again after it stops.'
    )


def test_streaming_and_background_jobs_use_the_same_language_rule() -> None:
    assert (
        localized_error_for_language(
            "zh-CN", chinese="Agent 执行失败。", status=500
        )
        == "Agent 执行失败。"
    )
    assert (
        localized_error_for_language(
            "en-US", chinese="Agent 执行失败。", status=500
        )
        == "The local service hit an unexpected error. Check the terminal for details."
    )
    assert (
        localized_error_for_language(
            "en-US", chinese="引用素材不属于当前工程。", status=409,
            code="operation_rejected",
        )
        == "The item changed or is busy. Reload it and try again."
    )


def test_another_window_is_not_reported_as_busy_storage() -> None:
    chinese = "该项目正在其他窗口中打开，请先关闭后再试。"
    assert localized_error(request("zh-CN"), chinese=chinese, status=409, code="project_open_elsewhere") == chinese
    english = localized_error(request("en-US"), chinese=chinese, status=409, code="project_open_elsewhere")
    assert "another window" in english and "busy" not in english
