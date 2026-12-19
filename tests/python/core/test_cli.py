"""CLI entry points against the real API and persistent project store."""
import json
import re
from pathlib import Path
import shlex
import subprocess
import sys
from unittest.mock import Mock
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import httpx
import pytest
import typer
from typer.testing import CliRunner

from opendirector import cli
from opendirector.domain.projects import ProjectError

from opendirector.application.library.voice_library import VoiceLibrary
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector_api.main import create_app


pytestmark = pytest.mark.cpu


@pytest.fixture(autouse=True)
def explicitly_configured_api(monkeypatch):
    monkeypatch.setenv('OPENDIRECTOR_API_URL', 'http://127.0.0.1:18000')


def test_cli_preserves_the_font_error_code_and_english_diagnostic(tmp_path, monkeypatch):
    api = TestClient(create_app(LocalProjects(tmp_path)))
    original_client = httpx.Client
    def forward(request):
        response = api.request(request.method, request.url.path, headers=dict(request.headers), content=request.read())
        return httpx.Response(response.status_code, json=response.json())
    monkeypatch.setattr(cli.httpx, 'Client', lambda **kwargs:
        original_client(**kwargs, transport=httpx.MockTransport(forward)))
    client = cli.Client(None, 'http://localhost', None, None)
    try:
        with pytest.raises(ProjectError) as failure:
            client.request('POST', '/api/creation/fonts/inspect', content=b'not a font')
        assert failure.value.code == 'timeline_font_unsupported'
        assert str(failure.value) == 'Only static TTF and OTF fonts are supported.'
    finally:
        client.http.close()

@pytest.mark.parametrize('live', [False, True], ids=['http', 'agent'])
@pytest.mark.parametrize('options,expected', [
    ([], {}),
    (['--page-size', '150'], {'pageSize': 150}),
    (['--page-size', '45', '--after', 'opaque+/=', '--connection', 'scope'],
     {'pageSize': 45, 'after': 'opaque+/=', 'connectionId': 'scope'}),
])
def test_voice_list_forwards_pagination(live, options, expected, monkeypatch):
    model = str(uuid4())
    client = Mock(live=live, opened=False, operation_id=None)
    page = {'voices': [], 'connectionId': 'scope', 'nextCursor': 'next'}
    client.call.return_value = client.request.return_value = page
    monkeypatch.setattr(cli, 'Client', lambda *args: client)
    result = CliRunner().invoke(cli.app, ['voice', 'list', '--model', model, *options])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == page
    arguments = {'modelConfigId': model, **expected}
    if live:
        client.call.assert_called_once_with('voice_list', arguments)
    else:
        client.request.assert_called_once_with('GET', '/api/voices', params=arguments)


@pytest.mark.parametrize('size', ['0', '151'])
def test_voice_list_cli_rejects_invalid_page_size(size, monkeypatch):
    client = Mock(live=False, opened=False)
    monkeypatch.setattr(cli, 'Client', lambda *args: client)
    result = CliRunner().invoke(cli.app, ['voice', 'list', '--model', str(uuid4()), '--page-size', size])
    assert result.exit_code == 2
    assert 'Invalid value' in plain_help(result.output)
    client.request.assert_not_called()


@pytest.mark.parametrize('live', [False, True], ids=['http', 'agent'])
@pytest.mark.parametrize('select_model', [False, True])
def test_audio_transcribe_uses_project_tool_tasks(live, select_model, monkeypatch):
    source, task, model = [str(uuid4()) for _ in range(3)]
    client = Mock(live=live, opened=False)
    client.path.side_effect = lambda suffix: '/api/creation/projects/current' + suffix
    client.call.return_value = client.request.return_value = {'id': task, 'status': 'queued'}
    monkeypatch.setattr(cli, 'Client', lambda *args: client)
    options = ['--model', model] if select_model else []
    result = CliRunner().invoke(cli.app, ['audio', 'transcribe', '--asset-id', source,
        '--operation-id', task, *options])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)['id'] == task
    if live:
        client.call.assert_called_once_with('audio_transcribe', dict(taskId=task, sourceAssetId=source,
            **({'modelConfigId': model} if select_model else {})), identity=UUID(task))
    else:
        client.open.assert_called_once()
        client.request.assert_called_once_with('POST', '/api/creation/projects/current/tool-tasks', json=dict(
            id=task, tool='audio-transcribe', sourceAssetIds=[source], parameters={},
            **({'modelConfigIds': {'audio.transcribe': model}} if select_model else {})))


@pytest.mark.parametrize('live', [False, True], ids=['http', 'agent'])
@pytest.mark.parametrize('action', ['get', 'cancel', 'publish'])
def test_transcription_task_cli_uses_the_original_task(live, action, monkeypatch):
    task = str(uuid4())
    client = Mock(live=live, opened=False, operation_id=None)
    client.path.side_effect = lambda suffix: '/api/creation/projects/current' + suffix
    client.call.return_value = client.request.return_value = {'id': task, 'tool': 'audio-transcribe'}
    monkeypatch.setattr(cli, 'Client', lambda *args: client)
    result = CliRunner().invoke(cli.app, ['audio', 'transcription-task', task, '--action', action])
    assert result.exit_code == 0, result.output
    if live:
        client.call.assert_called_once_with('transcription_task', dict(taskId=task, action=action))
    else:
        assert client.request.call_args_list[0].args == ('GET', '/api/creation/projects/current/tool-tasks/' + task)
        assert client.request.call_count == (1 if action == 'get' else 2)


def test_voice_create_sends_private_fields_in_multipart_to_api(tmp_path, monkeypatch):
    model = ModelConfigs(tmp_path).save('audio', 'http://voice.test/v1', 'Drama3', '',
        connection_type='self_hosted', protocol='openai', auth_mode='none')['id']
    recording = tmp_path / 'private-take.wav'
    recording.write_bytes(b'isolated recording bytes')
    created = {'voiceId': 'confirmed-voice'}
    create = Mock(return_value=created)
    monkeypatch.setattr(VoiceLibrary, 'create', create)
    monkeypatch.delenv('OPENDIRECTOR_AGENT_SOCKET', raising=False)
    monkeypatch.delenv('OPENDIRECTOR_AGENT_HOST', raising=False)
    api = TestClient(create_app(LocalProjects(tmp_path)), headers={'X-OpenDirector-Request': '1'})
    requests = []
    api.event_hooks['request'].append(requests.append)
    monkeypatch.setattr(cli.httpx, 'Client', lambda **kwargs: api)

    result = CliRunner().invoke(cli.app, ['voice', 'create', str(recording), '--model', model,
        '--connection', 'fixture-scope', '--name', 'Private name', '--consent', 'private-consent',
        '--ref-text', '私人文本 & words', '--speaker-description', 'Private description'])
    assert result.exit_code == 0, result.exception
    assert json.loads(result.output) == created
    request, = requests
    assert request.url.path == '/api/voices'
    assert request.url.params.multi_items() == [('modelConfigId', model)]
    assert request.headers['content-type'].startswith('multipart/form-data; boundary=')
    create.assert_called_once_with(model, recording.read_bytes(), filename=recording.name,
        name='Private name', consent='private-consent', connection_id='fixture-scope',
        ref_text='私人文本 & words', speaker_description='Private description')


def test_agent_voice_create_forwards_recording_path(tmp_path, monkeypatch):
    model = str(uuid4())
    recording = tmp_path / 'take.wav'
    recording.touch()
    client = Mock(live=True, opened=False, operation_id=None)
    client.call.return_value = {'voiceId': 'confirmed-voice'}
    monkeypatch.setattr(cli, 'Client', lambda *args: client)
    result = CliRunner().invoke(cli.app, ['voice', 'create', str(recording), '--model', model,
        '--connection', 'scope', '--name', 'Voice'])
    assert result.exit_code == 0, result.exception
    client.call.assert_called_once_with('voice_create', {'modelConfigId': model, 'connectionId': 'scope',
                                                       'name': 'Voice', 'path': str(recording.resolve())}, identity=None)
    client.request.assert_not_called()


def test_asset_read_uses_turn_gateway(monkeypatch):
    client = Mock(live=True, opened=False, operation_id=None)
    monkeypatch.setattr(cli, 'Client', lambda *args: client)
    asset_id = str(uuid4())
    client.call.return_value = {'text': '第二场 夜', 'headings': [{'level': 1, 'paragraph': 1, 'textLine': 1}]}
    result = CliRunner().invoke(cli.app, ['asset', 'read', '--id', asset_id])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == client.call.return_value
    client.call.assert_called_once_with('read', {'path': f'asset:{asset_id}'})
    client.request.assert_not_called()


def test_cli_project_write_replay_and_lock(tmp_path, monkeypatch):
    api = TestClient(create_app(LocalProjects(tmp_path)), headers={"X-OpenDirector-Request": "1"})
    original_client = httpx.Client
    fail_geometry_read = False

    def forward(request):
        if fail_geometry_read and request.url.path.endswith("/queries"):
            return httpx.Response(503, json={"detail": "Geometry query temporarily unavailable"})
        response = api.request(request.method, request.url.path, headers=dict(request.headers),
                               content=request.read())
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs:
                        original_client(**kwargs, transport=httpx.MockTransport(forward)))
    runner = CliRunner()
    project, operation = uuid4(), uuid4()
    prefix = ["--project", str(project)]

    def invoke(arguments):
        result = runner.invoke(cli.app, prefix + arguments)
        assert result.exit_code == 0, result.output
        return json.loads(result.output)

    invoke(["project", "create", "--name", "CLI test"])
    command = ["--operation-id", str(operation), "asset", "write-text",
               "--name", "plan.txt", "--text", "Plan"]
    first = invoke(command)
    assert first["status"] == "applied"
    assert invoke(command) == first
    snapshot = invoke(["project", "show"])
    assert len(snapshot["assets"]) == 1
    asset = snapshot["assets"][0]
    assert invoke(["asset", "read", "--id", asset["id"]]) == "Plan"
    shown = invoke(["canvas", "add-material", "--asset", asset["id"], "--x", "20", "--y", "40"])
    assert shown["status"] == "applied"
    assert shown["canvasItems"][0]["position"] == {"x": 20, "y": 40}
    assert shown["canvasItems"][0]["width"] == 352
    item = invoke(["project", "show"])["canvasItems"][0]
    assert item["binding"]["objectRef"]["assetId"] == asset["id"]
    assert item["title"] == "plan.txt"
    named = invoke(["canvas", "add-material", "--asset", asset["id"], "--x", "20", "--y", "400", "--title", "Plan B"])
    assert next(value for value in invoke(["project", "show"])["canvasItems"]
                if value["id"] == named["canvasItems"][0]["id"])["title"] == "Plan B"

    file = tmp_path / "upload.txt"
    file.write_text("Imported text")
    import_operation = str(uuid4())
    imported = invoke(["--operation-id", import_operation, "asset", "import", str(file), "--kind", "text"])
    assert imported["status"] == "applied"
    assert invoke(["--operation-id", import_operation, "asset", "import", str(file), "--kind", "text"]) == imported
    assert len(invoke(["project", "show"])["assets"]) == 2

    model = ModelConfigs(tmp_path).save("video", "http://127.0.0.1:9999/v1",
        "FastVideo/FastVideo-FastH3-Omni-8-Step-V1", "",
        connection_type="self_hosted", protocol="vllm_omni", auth_mode="none", video_adapter="fasth3")
    found = invoke(["model", "list", "--kind", "video", "--search", "fasth3"])
    assert [entry["id"] for entry in found] == [model["id"]]
    assert invoke(["model", "show", model["modelId"]])["id"] == model["id"]
    assert invoke(["model", "show", model["id"]])["modelId"] == model["modelId"]
    created = invoke(["video", "create", "--model", model["modelId"], "--prompt", "A calm scene",
                      "--duration", "5", "--x", "450", "--y", "40", "--reference-item", item["id"]])
    spec = next(value for value in invoke(["project", "show"])["generationSpecs"]
                if value["id"] == created["specId"])
    assert spec["purpose"] == "generation" and spec["modelConfigId"] == model["id"]
    assert spec["parameters"]["durationSeconds"] == 5
    video = next(value for value in invoke(["project", "show"])["canvasItems"]
                 if value["id"] == created["itemId"])
    assert video["position"] == {"x": 450, "y": 40}
    assert created["canvasItems"][0]["position"] == video["position"]
    assert created["canvasItems"][0]["revision"] == video["revision"]
    submit = shlex.split(created["next"]["command"])
    assert submit[:3] == ["opendirector", "--project", str(project)]
    assert submit[3] == "--operation-id"
    assert submit[5:7] == ["generation", "submit"]
    assert f"generation_spec:{spec['id']}:{spec['revision']}" in submit
    assert "--expected-spec-revision" in submit
    references = invoke(["project", "show"])["references"]
    assert references[0]["source"]["id"] == item["id"]

    # Generic canvas commands and atomic batches use the same geometry receipt.
    moved = invoke(["canvas", "move", "--items",
        json.dumps([{"itemId": item["id"], "position": {"x": 60, "y": 80}}]),
        "--expected-version", f"canvas_item:{item['id']}:{item['revision']}"])
    geometry = moved["canvasItems"][0]
    assert geometry["position"] == {"x": 60, "y": 80}
    assert geometry["coordinateSpace"] == "canvas"
    unchanged = invoke(["canvas", "move", "--items",
        json.dumps([{"itemId": item["id"], "position": geometry["position"]}]),
        "--expected-version", f"canvas_item:{item['id']}:{geometry['revision']}"])
    assert unchanged["canvasItems"][0]["position"] == geometry["position"]
    batch = invoke(["creation", "batch", "--operations",
        json.dumps([{"type": "canvas.hide", "payload": {"itemId": item["id"]}}]),
        "--expected-version", f"canvas_item:{item['id']}:{unchanged['canvasItems'][0]['revision']}"])
    assert batch["canvasItems"][0]["visible"] is False
    assert batch["canvasItems"][0]["position"] == geometry["position"]

    parent_id = str(uuid4())
    invoke(["canvas", "show", "--item", json.dumps({
        "id": parent_id, "projectId": str(project), "kind": "group", "position": {"x": 1600, "y": 620},
    })])
    for language, x in (("zh-CN", 1650), ("en-US", 1670)):
        monkeypatch.setenv("OPENDIRECTOR_LANGUAGE", language)
        video = next(node for node in invoke(["project", "show"])["canvasItems"] if node["id"] == video["id"])
        placed = invoke(["canvas", "update", "--item-id", video["id"], "--parent-id", parent_id,
                         "--position-space", "canvas", "--position", json.dumps({"x": x, "y": 700}),
                         "--expected-version", f"canvas_item:{video['id']}:{video['revision']}"])
        assert placed["canvasPlacements"] == [{
            "itemId": video["id"], "parentId": parent_id, "position": {"x": x - 1600, "y": 80},
            "canvasPosition": {"x": x, "y": 700},
        }]
    ungrouped = invoke(["canvas", "update", "--item-id", video["id"], "--parent-id", "null",
                        "--preserve-canvas-position", "true", "--expected-version",
                        f"canvas_item:{video['id']}:{placed['canvasItems'][0]['revision']}"])
    assert ungrouped["canvasPlacements"][0]["parentId"] is None
    assert ungrouped["canvasPlacements"][0]["position"] == {"x": 1670, "y": 700}
    assert invoke(["project", "show"])["references"] == references

    fail_geometry_read = True
    readback_failed = invoke(["canvas", "add-material", "--asset", asset["id"], "--x", "900", "--y", "40"])
    assert readback_failed["status"] == "applied"
    assert "Geometry query temporarily unavailable" in readback_failed["geometryReadError"]
    fail_geometry_read = False
    assert any(value["id"] == readback_failed["itemId"]
               for value in invoke(["project", "show"])["canvasItems"])

    other_session = str(uuid4())
    assert api.post(f"/api/creation/projects/{project}/open",
                    headers={"X-OpenDirector-Session": other_session}).status_code == 200
    shared = invoke(["asset", "write-text", "--name", "shared.txt", "--text", "Shared"])
    assert shared["status"] == "applied"
    assert len(invoke(["project", "show"])["assets"]) == 3


def test_cli_repeated_trash_reports_the_missing_project(tmp_path, monkeypatch):
    """An accepted trash stores no receipt, so the same commandId is a 404.

    The workspace maps that 404 to success. The CLI reports it: the id may
    simply be wrong, and there is no stored receipt to replay.
    """
    api = TestClient(create_app(LocalProjects(tmp_path)), headers={"X-OpenDirector-Request": "1"})
    original_client = httpx.Client

    def forward(request):
        response = api.request(request.method, request.url.path, headers=dict(request.headers),
                               content=request.read())
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs:
                        original_client(**kwargs, transport=httpx.MockTransport(forward)))
    runner = CliRunner()
    project, operation = uuid4(), uuid4()
    prefix = ["--project", str(project)]

    def invoke(arguments):
        result = runner.invoke(cli.app, prefix + arguments)
        assert result.exit_code == 0, result.output
        return json.loads(result.output)

    invoke(["project", "create", "--name", "Trash once"])
    revision = invoke(["project", "show"])["project"]["revision"]
    command = ["--operation-id", str(operation), "project", "trash",
               "--expected-version", f"project:{project}:{revision}"]
    assert invoke(command)["status"] == "noop"
    repeated = runner.invoke(cli.app, prefix + command)
    # invoke() calls the Typer app directly, so the 404 leaves main()'s
    # formatter and surfaces as the request error. It is not a success.
    assert repeated.exit_code != 0
    assert repeated.exception is not None
    assert repeated.exception.status == 404
    assert repeated.exception.code == "not_found"


@pytest.fixture(params=[False, True], ids=['plain', 'color'])
def help_color(request, monkeypatch):
    monkeypatch.setenv('TERM', 'xterm-256color')
    if request.param:
        monkeypatch.delenv('NO_COLOR', raising=False)
        monkeypatch.setenv('FORCE_COLOR', '1')
    else:
        monkeypatch.delenv('FORCE_COLOR', raising=False)
        monkeypatch.setenv('NO_COLOR', '1')


def plain_help(value):
    return re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', value)


def test_cli_can_collaborate_or_explicitly_take_over_a_project_another_window_edits(tmp_path, monkeypatch):
    api = TestClient(create_app(LocalProjects(tmp_path)), headers={"X-OpenDirector-Request": "1"})
    original_client = httpx.Client

    def forward(request):
        response = api.request(request.method, request.url.path, headers=dict(request.headers), content=request.read())
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: original_client(**kwargs, transport=httpx.MockTransport(forward)))
    runner = CliRunner()
    project = str(uuid4())
    assert runner.invoke(cli.app, ["--project", project, "project", "create", "--name", "Take over"]).exit_code == 0
    window = {"X-OpenDirector-Session": str(uuid4())}
    path = f"/api/creation/projects/{project}"
    assert api.post(path + "/open", headers={**window, "X-OpenDirector-Persistent": "true"}).is_success
    write = ["asset", "write-text", "--name", "plan.txt", "--text", "Plan"]

    joined = runner.invoke(cli.app, ["--project", project, "--session", window["X-OpenDirector-Session"], *write])
    assert joined.exit_code == 0, joined.output
    assert json.loads(joined.output)["status"] == "applied"
    assert api.get(path + "/edit-session", headers=window).json() == {"mode": "edit"}

    together = runner.invoke(cli.app, ["--project", project, *write])
    assert together.exit_code == 0, together.output
    assert json.loads(together.output)['status'] == 'applied'
    events = api.get(path + '/changes').json()['events']
    assert events[-1]['source'] == 'external'
    assert api.get(path + "/edit-session", headers=window).json() == {"mode": "edit"}

    taken = runner.invoke(cli.app, ["--project", project, "--take-over", *write])
    assert taken.exit_code == 0, taken.output
    assert json.loads(taken.output)["status"] == "applied"
    assert api.get(path + "/edit-session", headers=window).json() == {"mode": "preview"}
    again = runner.invoke(cli.app, ["--project", project, "asset", "write-text", "--name", "notes.txt", "--text", "Notes"])
    assert again.exit_code == 0, again.output
    assert api.post(path + "/edit-session", headers=window).json() == {"mode": "edit"}

    monkeypatch.setenv("OPENDIRECTOR_LANGUAGE", "zh-CN")
    chinese = runner.invoke(cli.app, ["--project", project, *write])
    assert chinese.exit_code == 0, chinese.output
    assert api.get(path + '/edit-session', headers=window).json() == {'mode': 'edit'}
    monkeypatch.delenv("OPENDIRECTOR_LANGUAGE")

    kept = str(uuid4())
    held = runner.invoke(cli.app, ["--project", project, "--session", kept, "--take-over", *write])
    assert held.exit_code == 0, held.output
    assert api.get(path + "/edit-session", headers={"X-OpenDirector-Session": kept}).json() == {"mode": "edit"}


def test_a_cli_takeover_lease_expires_like_any_cli_lease(tmp_path, monkeypatch):
    from opendirector.infrastructure import local_projects
    api = TestClient(create_app(LocalProjects(tmp_path)), headers={"X-OpenDirector-Request": "1"})
    project = str(uuid4())
    path = f"/api/creation/projects/{project}"
    assert api.post(path + "/commands", json={"commandId": str(uuid4()), "projectId": project, "type": "project.create",
                                               "payload": {"name": "Lease"}}).is_success
    window, killed = {"X-OpenDirector-Session": str(uuid4())}, {"X-OpenDirector-Session": str(uuid4())}
    assert api.post(path + "/open", headers={**window, "X-OpenDirector-Persistent": "true"}).is_success
    assert api.post(path + "/edit-session", headers={**killed, "X-OpenDirector-Persistent": "false"}).json() == {"mode": "edit"}
    browser = {"X-OpenDirector-Session": str(uuid4())}
    later = local_projects.time.time() + LocalProjects.LEASE_SECONDS + 1
    monkeypatch.setattr(local_projects.time, "time", lambda: later)
    assert api.post(path + "/open", headers={"X-OpenDirector-Session": str(uuid4())}).is_success
    assert api.post(path + "/edit-session", headers=browser).json() == {"mode": "edit"}
    much_later = later + 10 * LocalProjects.LEASE_SECONDS
    monkeypatch.setattr(local_projects.time, "time", lambda: much_later)
    assert api.get(path + "/edit-session", headers=browser).json() == {"mode": "edit"}


def test_all_cli_business_commands_have_help(help_color):
    runner = CliRunner()
    for kind in cli.COMMANDS:
        namespace, action = kind.split(".", 1)
        result = runner.invoke(cli.app, [cli.kebab(namespace), cli.kebab(action), "--help"])
        assert result.exit_code == 0, (kind, result.output)
        assert "--file" in plain_help(result.output)


def test_parser_error_shows_specific_command_help(help_color):
    script = Path(__file__).resolve().parents[3] / "scripts/opendirector.py"
    result = subprocess.run([sys.executable, str(script), "video", "create", "--asset", "unknown"],
                            text=True, capture_output=True)
    assert result.returncode == 2
    assert "No such option: --asset" in result.stderr
    for option in ("--model", "--prompt", "--duration", "--first-frame", "--reference-item"):
        assert option in plain_help(result.stderr)


def test_source_launcher_handoff_preserves_spaced_unicode_arguments_and_exit_status(tmp_path):
    import os
    import shutil
    import venv
    root = tmp_path / 'checkout with spaces 中文'
    (root / 'scripts').mkdir(parents=True)
    script = root / 'scripts/opendirector.py'
    shutil.copyfile(Path(__file__).resolve().parents[3] / 'scripts/opendirector.py', script)
    package = root / 'packages/core/src/opendirector'
    package.mkdir(parents=True)
    (package / '__init__.py').write_text('')
    (package / 'cli.py').write_text(
        'import json,sys\ndef main():\n print(json.dumps(sys.argv[1:]))\n raise SystemExit(17)\n')
    venv.EnvBuilder(with_pip=False, symlinks=os.name != 'nt').create(root / '.venv')
    arguments = ['中文 𠮷 with spaces', 'quotes"and&symbols', '--help']
    result = subprocess.run([sys.executable, str(script), *arguments],
        env={**os.environ, 'PYTHONUTF8': '1'}, capture_output=True, text=True, timeout=20)
    assert result.returncode == 17, result.stderr
    assert json.loads(result.stdout) == arguments



def test_model_selector_requires_a_unique_exact_name():
    identity = str(uuid4())
    model = {"id": identity, "modelId": "Example-Lite", "kind": "video", "url": "http://localhost:9000"}
    other = {**model, "id": str(uuid4()), "url": "http://localhost:9001"}
    assert cli.select_model([model, other], identity.upper()) == model
    assert cli.select_model([model], "Example-Lite") == model
    with pytest.raises(cli.ProjectError, match="not found"):
        cli.select_model([model], "Example")
    with pytest.raises(cli.ProjectError, match="Multiple model configurations") as error:
        cli.select_model([model, other], "Example-Lite")
    assert identity in str(error.value) and other["id"] in str(error.value)


@pytest.mark.parametrize("transport", ["agent", "http"])
def test_accepted_cli_receipt_provides_wait_commands(monkeypatch, transport):
    project = uuid4()
    jobs = [str(uuid4()), str(uuid4())]
    receipt = {"status": "accepted", "projectId": str(project), "jobIds": jobs, "changed": []}
    monkeypatch.delenv("OPENDIRECTOR_AGENT_HOST", raising=False)
    if transport == "agent":
        monkeypatch.setenv("OPENDIRECTOR_AGENT_SOCKET", "/test-only.sock")
        client = cli.Client(project, None, None, None)
        monkeypatch.setattr(client, "call", lambda *args, **kwargs: receipt)
        endpoint = []
    else:
        monkeypatch.delenv("OPENDIRECTOR_AGENT_SOCKET", raising=False)
        url = "http://localhost:18765"
        client = cli.Client(project, url, None, None)
        monkeypatch.setattr(client, "request", lambda *args, **kwargs: receipt)
        endpoint = ["--url", url]

    spec = str(uuid4())
    result = client.execute("generation.submit", {"specId": spec, "expectedSpecRevision": 1},
        versions=[{"objectType": "generation_spec", "id": spec, "revision": 1}])
    command, = result["next"]["commands"]
    assert shlex.split(command) == ["opendirector", *endpoint, "--project", str(project),
        "job", "wait", *jobs, "--timeout", "60"]
    assert "next" not in receipt


def previous_delivery(snapshot, job):
    """The delivery job show built from a full project read before it asked job.status."""
    from opendirector.application.creation.creation_canvas import DELIVERY_GUIDANCE
    asset_id = job["asset"]["assetId"]
    results = [value for value in snapshot["results"] if value["asset"]["assetId"] == asset_id]
    adopted_specs = {spec["id"] for spec in snapshot["generationSpecs"]
        if any(value["id"] == spec.get("currentResultId") for value in results)}
    items = [item for item in snapshot["canvasItems"] if
        (item["binding"]["role"] == "generation" and item["binding"]["objectRef"]["id"] in adopted_specs
         and not item["binding"].get("materialOverride")) or
        (item["binding"]["role"] == "material" and item["binding"]["objectRef"]["assetId"] == asset_id)]
    artifacts = [{"id": value["id"], "role": value["role"], "variant": value["variant"],
                  "track": value["track"], "asset": value["asset"]}
                 for value in snapshot["results"]
                 if value["jobId"] == job["id"] and value["role"] != "primary"]
    return {"registered": True, "asset": job["asset"], "artifacts": artifacts, "adopted": bool(adopted_specs),
            "canvasItems": [{key: item[key] for key in ("id", "revision", "visible", "position", "width", "height")}
                            for item in items], "guidance": DELIVERY_GUIDANCE}


def delivery_variant(variant):
    """A real project snapshot whose succeeded job is delivered in one of several ways."""
    from test_creation_contracts import project_example
    snapshot = project_example()
    job = snapshot.jobs[0]
    items = list(snapshot.canvasItems)
    generated = next(index for index, item in enumerate(items) if item.binding.role == 'generation')
    if variant == 'candidate':
        snapshot = snapshot.model_copy(update={'generationSpecs': tuple(
            spec.model_copy(update={'currentResultId': None}) for spec in snapshot.generationSpecs)})
    if variant in {'material', 'override'}:
        material = next(item for item in items if item.binding.role == 'material')
        items.append(material.model_copy(update={'id': uuid4(), 'binding': material.binding.model_copy(
            update={'objectRef': job.asset})}))
    if variant == 'override':
        item = items[generated]
        items[generated] = item.model_copy(update={'binding': item.binding.model_copy(
            update={'materialOverride': job.asset})})
    return snapshot.model_copy(update={'canvasItems': tuple(items)}), job


@pytest.mark.parametrize('variant', ['adopted', 'candidate', 'material', 'override'])
def test_completed_job_inspection_takes_delivery_from_job_status(monkeypatch, variant):
    """job show reports the same delivery as before without reading the whole project."""
    from copy import deepcopy
    from types import SimpleNamespace
    from opendirector.application.creation.creation_canvas import CreationCanvas
    snapshot, job = delivery_variant(variant)
    canvas = CreationCanvas(SimpleNamespace(snapshot=lambda _: snapshot))
    record = job.model_dump(mode='json')
    before = deepcopy(record)
    monkeypatch.setenv('OPENDIRECTOR_AGENT_SOCKET', '/test-only.sock')
    client = cli.Client(snapshot.project.id, 'http://localhost:18765', None, None)
    calls = []

    def call(name, arguments, **kwargs):
        calls.append((name, arguments['type']))
        assert name == 'query'
        if arguments['type'] == 'job.get':
            return record
        assert arguments == {'type': 'job.status', 'objectIds': [record['id']], 'waitSeconds': 0}
        return json.loads(json.dumps(canvas.job_states(snapshot.project.id, (job.id,))))

    def full_read():
        raise AssertionError('job show must not read the whole project')
    monkeypatch.setattr(client, 'call', call)
    monkeypatch.setattr(client, 'snapshot', full_read)
    try:
        response = client.query('job.get', objectId=record['id'])
        assert calls == [('query', 'job.get'), ('query', 'job.status')]
        assert response['delivery'] == previous_delivery(snapshot.model_dump(mode='json'), record)
        assert {key: value for key, value in response.items() if key != 'delivery'} == record
        assert record == before and 'delivery' not in record
        expected = {'adopted': (True, 1), 'candidate': (False, 0), 'material': (True, 2), 'override': (True, 1)}
        assert (response['delivery']['adopted'], len(response['delivery']['canvasItems'])) == expected[variant]
    finally:
        client.http.close()


def test_job_inspection_without_a_result_reads_nothing_more(monkeypatch):
    monkeypatch.setenv('OPENDIRECTOR_AGENT_SOCKET', '/test-only.sock')
    client = cli.Client(uuid4(), 'http://localhost:18765', None, None)
    calls = []

    def call(name, arguments, **kwargs):
        calls.append(arguments['type'])
        return {'id': str(uuid4()), 'status': 'running', 'asset': None}
    monkeypatch.setattr(client, 'call', call)
    try:
        assert 'delivery' not in client.query('job.get', objectId=str(uuid4()))
        assert calls == ['job.get']
    finally:
        client.http.close()


def test_spec_uuid_override_reports_json_help_without_executing(monkeypatch, tmp_path):
    monkeypatch.setattr(cli.Client, 'execute', lambda *args, **kwargs: pytest.fail('Invalid input reached execution'))
    file = tmp_path / 'update.json'
    file.write_text(json.dumps({'type': 'generationSpec.update', 'payload': {'spec': {'id': str(uuid4())}}}))
    result = CliRunner().invoke(cli.app, ['generation-spec', 'update', '--file', str(file), '--spec', str(uuid4())])
    assert result.exit_code != 0
    message = str(result.exception)
    assert '--spec needs a complete JSON object' in message
    assert 'payload.spec.id' in message and 'omit --spec' in message


def test_partial_spec_update_reports_missing_fields_before_execution(monkeypatch):
    monkeypatch.setattr(cli.Client, 'execute', lambda *args, **kwargs: pytest.fail('Partial spec reached execution'))
    spec = {'id': str(uuid4()), 'projectId': str(uuid4()), 'revision': 1, 'kind': 'video',
            'parameters': {'aspectRatio': '1:1'}}
    result = CliRunner().invoke(cli.app, ['generation-spec', 'update', '--spec', json.dumps(spec)])
    assert result.exit_code != 0
    message = str(result.exception)
    for field in ('purpose', 'modelConfigId', 'prompt', 'promptContent', 'currentResultId'):
        assert 'payload.spec.' + field in message
    assert 'query object.get' in message and 'current expected version' in message


def test_asset_query_error_suggests_existing_queries(monkeypatch):
    monkeypatch.setattr(cli.Client, 'query', lambda *args, **kwargs: pytest.fail('Invalid query reached execution'))
    result = CliRunner().invoke(cli.app, ['query', 'asset', '--object-id', str(uuid4())])
    assert result.exit_code != 0
    assert 'query object.get' in str(result.exception)
    assert 'query asset.preview' in str(result.exception)


def test_full_spec_file_update_preserves_fields_and_rejects_stale_version(tmp_path, monkeypatch):
    api = TestClient(create_app(LocalProjects(tmp_path)), headers={'X-OpenDirector-Request': '1'})
    original_client = httpx.Client
    def forward(request):
        response = api.request(request.method, request.url.path, headers=dict(request.headers), content=request.read())
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)
    monkeypatch.setattr(cli.httpx, 'Client', lambda **kwargs:
        original_client(**kwargs, transport=httpx.MockTransport(forward)))
    runner = CliRunner()
    project, identity = str(uuid4()), str(uuid4())
    def invoke(args):
        return runner.invoke(cli.app, ['--project', project, *args])
    assert invoke(['project', 'create', '--name', 'Full spec update']).exit_code == 0
    spec = {'id': identity, 'projectId': project, 'revision': 1, 'kind': 'video', 'purpose': 'generation',
            'modelConfigId': None, 'prompt': 'Keep this prompt', 'promptContent': None,
            'currentResultId': None, 'parameters': {'durationSeconds': 5.0, 'resolution': '768P'}}
    result = invoke(['generation-spec', 'create', '--spec', json.dumps(spec)])
    assert result.exit_code == 0, result.output or str(result.exception)
    before = json.loads(invoke(['project', 'show']).output)['generationSpecs'][0]
    full = {**before, 'parameters': {**before['parameters'], 'aspectRatio': '1:1'}}
    file = tmp_path / 'update.json'
    file.write_text(json.dumps({'type': 'generationSpec.update', 'payload': {'spec': full},
        'expectedVersions': [{'objectType': 'generation_spec', 'id': identity, 'revision': before['revision']}]}))
    result = invoke(['generation-spec', 'update', '--file', str(file)])
    assert result.exit_code == 0, result.output or str(result.exception)
    after = json.loads(invoke(['project', 'show']).output)['generationSpecs'][0]
    assert after['prompt'] == before['prompt'] and after['modelConfigId'] == before['modelConfigId']
    assert after['parameters']['durationSeconds'] == 5.0 and after['parameters']['aspectRatio'] == '1:1'
    stale = invoke(['generation-spec', 'update', '--file', str(file)])
    assert stale.exit_code != 0
    assert json.loads(invoke(['project', 'show']).output)['generationSpecs'][0] == after


def test_spec_update_help_explains_replacement_and_json():
    result = CliRunner().invoke(cli.app, ['generation-spec', 'update', '--help'], terminal_width=200)
    assert result.exit_code == 0
    assert re.search(r'not a(?:\s|│)*spec ID', plain_help(result.output))
    assert 'Replace the complete generation configuration' in ' '.join(plain_help(result.output).split())


def test_timeline_default_font_is_offline_and_does_not_open_a_project(monkeypatch, tmp_path):
    from hashlib import sha256
    from opendirector import installation
    monkeypatch.setenv('OPENDIRECTOR_ROOT', str(tmp_path / 'unused'))
    def forbidden(*args, **kwargs):
        raise AssertionError('Read-only font discovery must not call the API')
    monkeypatch.setattr(cli.Client, 'request', forbidden)
    monkeypatch.setattr(cli.Client, 'call', forbidden)
    result = CliRunner().invoke(cli.app, ['timeline', 'default-font'])
    assert result.exit_code == 0, result.output
    value = json.loads(result.output)
    path = Path(value['path'])
    assert path == installation.default_timeline_font()
    assert value['version'] == '2.004'
    assert value['fingerprint'] == 'sha256:' + sha256(path.read_bytes()).hexdigest()
    assert not (tmp_path / 'unused').exists()


def wait_context(monkeypatch, states):
    """Record every server call job wait makes."""
    from types import SimpleNamespace
    calls = []
    states = list(states)

    def query(kind, **arguments):
        calls.append((kind, arguments))
        return states.pop(0) if len(states) > 1 else states[0]
    return SimpleNamespace(command_path="job wait", obj=SimpleNamespace(command="", query=query)), calls


TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}


def test_job_wait_covers_every_job_in_one_call_per_window(monkeypatch, capsys):
    jobs = [str(uuid4()), str(uuid4())]
    context, calls = wait_context(monkeypatch, [
        {"jobs": [{"id": jobs[0], "status": "running"}, {"id": jobs[1], "status": "queued"}]},
        {"jobs": [{"id": jobs[0], "status": "succeeded"}, {"id": jobs[1], "status": "succeeded"}]},
    ])
    cli.job_wait(context, [UUID(job) for job in jobs], False, 300)
    assert [kind for kind, _ in calls] == ["job.status", "job.status"]
    assert calls[0][1]["objectIds"] == jobs
    assert calls[0][1]["until"] == "all"
    assert calls[0][1]["waitSeconds"] == cli.WAIT_WINDOW
    emitted = json.loads(capsys.readouterr().out)
    assert emitted["completed"] == 2 and emitted["failed"] == 0


def test_job_wait_all_waits_for_unfinished_jobs_without_naming_ids(monkeypatch, capsys):
    job = str(uuid4())
    context, calls = wait_context(monkeypatch, [{"jobs": [{"id": job, "status": "succeeded"}]}])
    cli.job_wait(context, None, True, 30)
    assert calls[0][1]["objectIds"] == []
    assert json.loads(capsys.readouterr().out)["completed"] == 1


def test_job_wait_reports_a_failure_that_settles_while_it_waits(monkeypatch, capsys):
    jobs = [str(uuid4()), str(uuid4())]
    context, calls = wait_context(monkeypatch, [
        {"jobs": [{"id": jobs[0], "status": "running"}, {"id": jobs[1], "status": "running"}]},
        {"jobs": [{"id": jobs[0], "status": "succeeded"},
                  {"id": jobs[1], "status": "failed", "errorDetails": {"category": "provider"}}]},
    ])
    with pytest.raises(typer.Exit) as error:
        cli.job_wait(context, [UUID(job) for job in jobs], False, 300)
    assert error.value.exit_code == 1
    assert calls[1][1]["objectIds"] == jobs
    emitted = json.loads(capsys.readouterr().out)
    assert emitted["completed"] == 1 and emitted["failed"] == 1
    assert emitted["jobs"][1]["errorDetails"] == {"category": "provider"}
    assert "errorDetails" in emitted["note"]


def test_job_wait_says_so_when_nothing_is_running(monkeypatch, capsys):
    context, calls = wait_context(monkeypatch, [{"jobs": []}])
    cli.job_wait(context, None, True, 30)
    assert calls[0][1]["objectIds"] == []
    emitted = json.loads(capsys.readouterr().out)
    assert emitted["jobs"] == [] and emitted["completed"] == 0 and emitted["failed"] == 0
    assert "still running" in emitted["note"]


def test_a_wait_window_fits_the_agent_socket_timeout():
    """One wait window plus its snapshot read must answer before the read times out."""
    assert cli.WAIT_WINDOW + 60 <= cli.SOCKET_TIMEOUT
    assert cli.WAIT_WINDOW > 0


def test_job_wait_reports_failure_and_timeout_with_distinct_exit_codes(monkeypatch, capsys):
    job = str(uuid4())
    failed, _ = wait_context(monkeypatch, [{"jobs": [{"id": job, "status": "failed"}]}])
    with pytest.raises(typer.Exit) as error:
        cli.job_wait(failed, [UUID(job)], False, 30)
    assert error.value.exit_code == 1
    assert json.loads(capsys.readouterr().out)["failed"] == 1
    running, _ = wait_context(monkeypatch, [{"jobs": [{"id": job, "status": "running"}]}])
    with pytest.raises(typer.Exit) as error:
        cli.job_wait(running, [UUID(job)], False, 0)
    assert error.value.exit_code == 2
    assert json.loads(capsys.readouterr().out)["timeout"] is True


def test_project_show_summary_keeps_every_identity_without_record_bodies(monkeypatch, capsys):
    from types import SimpleNamespace
    def asset(index):
        return {"id": str(uuid4()), "revision": 1, "kind": "image", "name": f"asset-{index}",
                "metadata": {"width": 2048, "height": 2048, "durationSeconds": None},
                "fingerprint": "sha256:" + "a" * 64, "provenance": {"prompt": "x" * 4096}, "source": {"path": "/tmp/asset.png"}}
    snapshot = {"project": {"id": str(uuid4()), "name": "Demo", "revision": 7},
                "assets": [asset(index) for index in range(40)],
                "canvasItems": [{"id": str(uuid4()), "revision": 2, "kind": "image", "visible": True,
                                 "position": {"x": 0, "y": 0}, "width": 352, "height": 198,
                                 "binding": {"role": "generation", "objectRef": {"id": str(uuid4())}}}],
                "generationSpecs": [{"id": str(uuid4()), "revision": 3, "purpose": "generation",
                                     "modelConfigId": str(uuid4()), "currentResultId": None}],
                "jobs": [{"id": str(uuid4()), "revision": 2, "status": "succeeded", "phase": "complete"}],
                "results": [{"id": str(uuid4()), "jobId": str(uuid4()), "asset": {"assetId": str(uuid4())}}],
                "references": [], "editorDocuments": []}
    client = SimpleNamespace(command="", live=False, snapshot=lambda: snapshot)
    context = SimpleNamespace(command_path="project show", obj=client)
    cli.project_show(context, True)
    summary = json.loads(capsys.readouterr().out)
    assert len(summary["assets"]) == 40 and summary["assets"][0]["width"] == 2048
    assert summary["project"]["revision"] == 7
    assert summary["counts"]["assets"] == 40
    assert "fingerprint" not in summary["assets"][0] and "provenance" not in summary["assets"][0]
    assert len(json.dumps(summary)) * 4 < len(json.dumps(snapshot))


def test_project_show_summary_keeps_reference_and_editor_identities(monkeypatch, capsys):
    """reference.update and editor.save take these IDs, so the summary must carry them."""
    from types import SimpleNamespace
    reference, document = str(uuid4()), str(uuid4())
    snapshot = {"project": {"id": str(uuid4()), "name": "Demo", "revision": 7},
                "references": [{"id": reference, "revision": 4, "targetSpecId": str(uuid4()),
                                 "binding": "pinned", "role": "first_frame", "order": 2, "active": True,
                                 "source": {"assetId": str(uuid4()), "fingerprint": "sha256:" + "b" * 64}}],
                "editorDocuments": [{"id": document, "revision": 9, "kind": "timeline", "title": "Main",
                                      "data": {"tracks": [1, 2, 3]}}]}
    client = SimpleNamespace(command="", live=False, snapshot=lambda: snapshot)
    context = SimpleNamespace(command_path="project show", obj=client)
    cli.project_show(context, True)
    summary = json.loads(capsys.readouterr().out)
    assert summary["references"] == [{"id": reference, "revision": 4, "targetSpecId": snapshot["references"][0]["targetSpecId"],
                                      "binding": "pinned", "role": "first_frame", "order": 2, "active": True}]
    assert summary["editorDocuments"] == [{"id": document, "revision": 9, "kind": "timeline", "title": "Main"}]
    assert summary["counts"]["references"] == 1 and summary["counts"]["editorDocuments"] == 1


def test_capabilities_lists_commands_and_query_types_once(help_color):
    result = CliRunner().invoke(cli.app, ["capabilities", "--compact"])
    assert result.exit_code == 0, result.output
    digest = json.loads(result.output)
    kinds = {entry["type"]: entry for entry in digest["commands"] if entry.get("type")}
    assert {"generation.submit", "canvas.createGeneration", "generationSpec.update", "job.cancel"} <= set(kinds)
    assert all(entry["summary"] and entry["command"].strip() == entry["command"] for entry in digest["commands"])
    assert kinds["canvas.show"]["required"] == ["item"]
    assert kinds["generation.submit"]["required"] == ["expectedSpecRevision", "specId"]
    assert "fields" not in kinds["generation.submit"]
    assert {"job.status", "job.get", "canvas.status"} <= set(digest["queries"])
    assert digest["wait"] == "opendirector job wait --all"
    assert "opendirector --help" not in result.output


def test_capabilities_names_commands_that_have_no_command_model(help_color):
    """Discovery must cover the parser, not only commands built from a model."""
    result = CliRunner().invoke(cli.app, ["capabilities", "--compact"])
    assert result.exit_code == 0, result.output
    listed = {entry["command"]: entry for entry in json.loads(result.output)["commands"]}
    assert {"job wait", "job show", "project show", "query", "model list", "model show",
            "audio transcribe", "audio transcription-task",
            "model availability", "asset import", "video create", "video compress",
            "video compression-task", "video structure-reference", "video structure-reference-task",
            "video blockout", "video blockout-task", "canvas add-material",
            "canvas text create", "timeline import", "timeline export", "timeline default-font",
            "voice list", "voice create", "voice delete"} <= set(listed)
    assert listed["canvas add-material"]["required"] == ["asset", "x", "y"]
    assert listed["job show"]["required"] == ["job_id"]
    assert "options" not in listed["job show"]
    assert set(listed["video compress"]["required"]) == {"asset_id", "operation_id"}
    assert listed["video compression-task"]["required"] == ["task_id"]
    assert set(listed["video structure-reference"]["required"]) == {"asset_id", "operation_id"}
    assert listed["video structure-reference-task"]["required"] == ["task_id"]
    assert set(listed["video blockout"]["required"]) == {"asset_id", "operation_id"}
    assert listed["video blockout-task"]["required"] == ["task_id"]
    result = CliRunner().invoke(cli.app, ["capabilities"])
    assert result.exit_code == 0, result.output
    detailed = {entry["command"]: entry for entry in json.loads(result.output)["commands"]}
    query_options = {option.split()[-1] for option in detailed["query"]["options"]}
    assert "--asset-id" not in query_options
    assert "--object-id" in query_options
    assert {"--asset-id", "--operation-id", "--preset"} <= set(detailed["video compress"]["options"])
    assert "--action" in detailed["video compression-task"]["options"]
    assert {"--asset-id", "--operation-id", "--resolution", "--subjects"} <= set(detailed["video structure-reference"]["options"])
    assert "--action" in detailed["video structure-reference-task"]["options"]
    assert {"--asset-id", "--operation-id"} <= set(detailed["video blockout"]["options"])
    assert "--action" in detailed["video blockout-task"]["options"]


def test_agent_cli_discovers_one_command_for_a_visible_timeline(help_color):
    result = CliRunner().invoke(cli.app, ["capabilities", "--compact"])
    assert result.exit_code == 0, result.output
    commands = {entry["command"]: entry for entry in json.loads(result.output)["commands"]}
    assert "timeline create" in commands, "Agent CLI needs a command that creates a timeline on the canvas"
    assert commands["timeline create"]["type"] == "timeline.create"
    assert set(commands["timeline create"]["required"]) == {"document", "itemId"}
    assert "timeline create" in commands["editor create"]["summary"]


@pytest.mark.parametrize("live", [False, True], ids=["http", "agent"])
def test_revision_scoped_object_queries_use_head_snapshot_before_shared_records(tmp_path, monkeypatch, live):
    import asyncio
    from opendirector.agent.tools import AgentTools
    from opendirector.application.creation.creation_canvas import CreationCanvas
    from opendirector.domain.creation.commands import ObjectQuery
    from opendirector.domain.creation.validation import ContractError
    from opendirector.infrastructure.creation_projects import CreationProjects

    local = LocalProjects(tmp_path)
    projects = CreationProjects(local)
    api = TestClient(create_app(local), headers={"X-OpenDirector-Request": "1"})
    original_client = httpx.Client

    def forward(request):
        response = api.request(request.method, request.url.path, headers=dict(request.headers), content=request.read())
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs:
                        original_client(**kwargs, transport=httpx.MockTransport(forward)))
    project_id, turn_id = uuid4(), uuid4()
    runner = CliRunner()
    monkeypatch.delenv("OPENDIRECTOR_AGENT_SOCKET", raising=False)
    monkeypatch.delenv("OPENDIRECTOR_AGENT_HOST", raising=False)
    created = runner.invoke(cli.app, ["--project", str(project_id), "project", "create", "--name", "Head first"])
    assert created.exit_code == 0, created.output

    if live:
        session = str(uuid4())
        projects.open(project_id, session)
        business = AgentTools(projects, None, ModelConfigs(tmp_path))
        monkeypatch.setenv("OPENDIRECTOR_AGENT_SOCKET", "in-process-test")
        monkeypatch.setattr(cli.Client, "call", lambda self, name, arguments, *, identity=None:
            asyncio.run(business.execute(project_id, turn_id, session, str(identity or uuid4()),
                                         name, arguments, roots=[], config=None, native_runtime="codex")))

    def invoke(args, *, content=None, status=0):
        result = runner.invoke(cli.app, ["--project", str(project_id), *args], input=content)
        assert result.exit_code == status, result.output
        return json.loads(result.output)

    first = invoke(["canvas", "text", "create", "--file", "-", "--title", "One", "--x", "10", "--y", "20"], content="v1")
    second = invoke(["canvas", "text", "create", "--file", "-", "--title", "Two", "--x", "300", "--y", "20"], content="v1")
    first_id, second_id = first["itemId"], second["itemId"]

    monkeypatch.setattr(CreationProjects, "history",
                        lambda *args, **kwargs: pytest.fail("object.get must not deep-copy full commit history"))

    updated = invoke(["canvas", "text", "update", "--id", first_id, "--file", "-",
                      "--expected-version", f"canvas_item:{first_id}:1"], content="v2")
    assert updated["canvasItems"][0]["revision"] == 2

    moved = invoke(["creation", "batch", "--operations", json.dumps([{
        "type": "canvas.move",
        "payload": {"items": [
            {"itemId": first_id, "position": {"x": 50, "y": 60}},
            {"itemId": second_id, "position": {"x": 400, "y": 60}},
        ]},
    }]), "--expected-version", f"canvas_item:{first_id}:2", "--expected-version", f"canvas_item:{second_id}:1"])
    assert {row["id"]: row["revision"] for row in moved["canvasItems"]} == {first_id: 3, second_id: 2}

    canvas = CreationCanvas(projects)
    with monkeypatch.context() as head_only:
        head_only.setattr(CreationProjects, "records",
                          lambda *args, **kwargs: pytest.fail("head revision lookup must not scan commit records"))
        current = canvas.query_snapshot(ObjectQuery(
            queryId=uuid4(), type="object.get", projectId=project_id, objectId=UUID(first_id), revision=3))
        assert current.position.x == 50 and current.revision == 3

    before = [record.model_dump_json() for record in projects.records(project_id)]
    shared_items = {id(item) for record in projects.records(project_id) for item in record.snapshot.canvasItems}
    shared_positions = {id(item.position) for record in projects.records(project_id) for item in record.snapshot.canvasItems}
    historical = canvas.query_snapshot(ObjectQuery(
        queryId=uuid4(), type="object.get", projectId=project_id, objectId=UUID(first_id), revision=1))
    assert historical.position.x == 10 and historical.revision == 1
    assert id(historical) not in shared_items and id(historical.position) not in shared_positions
    assert invoke(["query", "object.get", "--object-id", first_id, "--file", "-"],
                  content=json.dumps({"revision": 1}))["position"] == {"x": 10.0, "y": 20.0}
    failed = runner.invoke(cli.app, ["--project", str(project_id), "query", "object.get", "--object-id", first_id, "--file", "-"],
                           input=json.dumps({"revision": 99}))
    assert failed.exit_code == 1 and failed.exception is not None
    assert [record.model_dump_json() for record in projects.records(project_id)] == before

    with pytest.raises(ContractError) as missing:
        canvas.query_snapshot(ObjectQuery(
            queryId=uuid4(), type="object.get", projectId=project_id, objectId=UUID(first_id), revision=99))
    assert missing.value.issue.code == "missing_object"
    with pytest.raises(ContractError) as not_a_job:
        canvas.query_snapshot(ObjectQuery(
            queryId=uuid4(), type="job.get", projectId=project_id, objectId=UUID(first_id), revision=3))
    assert not_a_job.value.issue.code == "missing_object"


def test_cli_defers_command_schemas_and_http_client_until_used(help_color):
    probe = """
import json
import os
import sys
from uuid import uuid4
import httpx
from pydantic import BaseModel
from typer.testing import CliRunner

schemas = []
original_schema = BaseModel.model_json_schema

def record_schema(cls, *args, **kwargs):
    schemas.append(cls.__name__)
    return original_schema.__func__(cls, *args, **kwargs)

BaseModel.model_json_schema = classmethod(record_schema)

http_clients = 0
original_http = httpx.Client

def record_http(*args, **kwargs):
    global http_clients
    http_clients += 1
    return original_http(*args, **kwargs)

httpx.Client = record_http

from opendirector import cli

after_import_schemas = list(schemas)
loaded_modules = [
    name for name in ("opendirector.agent.tools", "opendirector.application.creation.creation_canvas")
    if name in sys.modules
]

os.environ["OPENDIRECTOR_AGENT_SOCKET"] = "/tmp/unused-agent.sock"
project_id = str(uuid4())
spec_id = str(uuid4())

def fake_call(self, name, arguments, *, identity=None):
    if name == "read_project":
        return {"project": {"project": {"id": project_id, "name": "Lazy", "revision": 1}}}
    return {"status": "applied", "projectId": project_id, "changed": []}

cli.Client.call = fake_call
runner = CliRunner()

summary = runner.invoke(cli.app, ["--project", project_id, "project", "show", "--summary"])
assert summary.exit_code == 0, summary.output
after_summary_schemas = list(schemas)
live_http_clients = http_clients

submitted = runner.invoke(cli.app, [
    "--project", project_id, "generation", "submit",
    "--spec-id", spec_id, "--expected-spec-revision", "1",
    "--expected-version", f"generation_spec:{spec_id}:1",
])
assert submitted.exit_code == 0, submitted.output
after_submit_schemas = list(schemas)

print(json.dumps({
    "afterImportSchemas": after_import_schemas,
    "loadedModules": loaded_modules,
    "afterSummarySchemas": after_summary_schemas,
    "liveHttpClients": live_http_clients,
    "afterSubmitSchemas": after_submit_schemas,
}))
"""
    completed = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=20)
    report = json.loads(completed.stdout)
    assert report["afterImportSchemas"] == []
    assert report["loadedModules"] == []
    assert report["afterSummarySchemas"] == []
    assert report["liveHttpClients"] == 0
    assert report["afterSubmitSchemas"] == ["GenerationSubmit"]

    runner = CliRunner()
    editor_help = runner.invoke(cli.app, ["editor", "save", "--help"], terminal_width=120)
    assert editor_help.exit_code == 0, editor_help.output
    rendered = plain_help(editor_help.output)
    assert "Example command document for --file:" in rendered
    assert '"type": "editor.save"' in rendered
    assert '"expectedVersions"' in rendered

    branch_help = runner.invoke(cli.app, ["editor", "save", "--help-field", "payload.document@timeline"])
    assert branch_help.exit_code == 0, branch_help.output
    branch = json.loads(branch_help.output)
    assert branch["path"] == "payload.document@timeline"
    assert "data" in branch["fields"]

    create_help = runner.invoke(cli.app, ["project", "create", "--help"], terminal_width=120)
    assert create_help.exit_code == 0, create_help.output
    assert "Example command document for --file:" not in plain_help(create_help.output)


@pytest.mark.parametrize("live", [False, True], ids=["http", "agent"])
def test_receipt_show_works_in_http_and_agent_modes_and_reports_missing_receipt(tmp_path, monkeypatch, live):
    import asyncio
    from opendirector.agent.tools import AgentTools
    from opendirector.infrastructure.creation_projects import CreationProjects

    local = LocalProjects(tmp_path)
    projects = CreationProjects(local)
    api = TestClient(create_app(local), headers={"X-OpenDirector-Request": "1"})
    original_client = httpx.Client

    def forward(request):
        response = api.request(request.method, request.url.path, headers=dict(request.headers), content=request.read())
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs:
                        original_client(**kwargs, transport=httpx.MockTransport(forward)))
    project_id, turn_id, operation_id = uuid4(), uuid4(), uuid4()
    runner = CliRunner()
    monkeypatch.delenv("OPENDIRECTOR_AGENT_SOCKET", raising=False)
    monkeypatch.delenv("OPENDIRECTOR_AGENT_HOST", raising=False)
    created = runner.invoke(cli.app, ["--project", str(project_id), "project", "create", "--name", "Receipts"])
    assert created.exit_code == 0, created.output

    if live:
        session = str(uuid4())
        projects.open(project_id, session)
        business = AgentTools(projects, None, ModelConfigs(tmp_path))
        monkeypatch.setenv("OPENDIRECTOR_AGENT_SOCKET", "in-process-test")
        monkeypatch.setattr(cli.Client, "call", lambda self, name, arguments, *, identity=None:
            asyncio.run(business.execute(project_id, turn_id, session, f"cli:{identity or uuid4()}",
                                         name, arguments, roots=[], config=None, native_runtime="codex")))

    applied = runner.invoke(cli.app, [
        "--project", str(project_id), "--operation-id", str(operation_id),
        "asset", "write-text", "--name", "receipt.md", "--text", "hello receipt",
    ])
    assert applied.exit_code == 0, applied.output
    receipt = json.loads(applied.output)
    assert receipt["status"] == "applied"

    looked_up = runner.invoke(cli.app, ["--project", str(project_id), "receipt", "show", str(operation_id)])
    assert looked_up.exit_code == 0, looked_up.output
    assert json.loads(looked_up.output) == receipt

    missing = runner.invoke(cli.app, ["--project", str(project_id), "receipt", "show", str(uuid4())])
    assert missing.exit_code == 1
    assert isinstance(missing.exception, ProjectError) and missing.exception.code == "missing_receipt"

    caps = json.loads(runner.invoke(cli.app, ["capabilities", "--compact"]).output)
    assert "receipt.get" in caps["queries"]
    assert any(entry["command"] == "receipt show" for entry in caps["commands"])


@pytest.mark.parametrize("language", ["en-US", "zh-CN"])
def test_cli_main_preserves_command_conflict_guidance_and_receipt_command_end_to_end(tmp_path, language):
    import asyncio
    import os
    import tempfile
    from opendirector.agent.cli_transport import turn_environment
    from opendirector.agent.context import RunContext
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools
    from opendirector.domain.creation.commands import parse_command
    from opendirector.infrastructure.creation_projects import CreationProjects

    projects = CreationProjects(LocalProjects(tmp_path))
    project_id = uuid4()
    session = str(uuid4())
    projects.execute(parse_command(dict(
        commandId=uuid4(), projectId=project_id, type="project.create", payload={"name": "Conflict E2E"},
    )), source="ui")
    projects.open(project_id, session)
    business = AgentTools(projects, None, ModelConfigs(tmp_path))
    run = RunContext(runtime="codex", project_id=project_id, turn_id=uuid4(), session=session,
                     directory=tmp_path, config=None, messages=[], selected_skills=[])
    gateway = ToolGateway(business, run)
    queue: asyncio.Queue = asyncio.Queue()

    async def exercise():
        work = tmp_path / "work"
        work.mkdir()
        with tempfile.TemporaryDirectory(prefix="od-cli-") as sock_dir:
            async with turn_environment(work, gateway, queue, Path(sock_dir)) as env:
                run_env = {**env, "OPENDIRECTOR_LANGUAGE": language,
                           "PYTHONPATH": os.environ.get("PYTHONPATH", "")}
                op_id = str(uuid4())

                def run_cli(args):
                    return subprocess.run(
                        [sys.executable, "-m", "opendirector.cli", *args],
                        env=run_env, capture_output=True, text=True, timeout=30,
                    )

                first = await asyncio.to_thread(run_cli, [
                    "--project", str(project_id), "--operation-id", op_id,
                    "asset", "write-text", "--name", "one.md", "--text", "first",
                ])
                assert first.returncode == 0, first.stdout + first.stderr
                first_receipt = json.loads(first.stdout)
                assert first_receipt["status"] == "applied"

                conflict = await asyncio.to_thread(run_cli, [
                    "--project", str(project_id), "--operation-id", op_id,
                    "asset", "write-text", "--name", "two.md", "--text", "changed",
                ])
                assert conflict.returncode == 1, conflict.stdout + conflict.stderr
                body = json.loads(conflict.stdout)
                expected_cmd = f"opendirector receipt show {op_id}"
                assert body["code"] == "command_conflict"
                assert body["receiptCommand"] == expected_cmd
                assert expected_cmd in body["guidance"]
                if language == "en-US":
                    assert expected_cmd in body["error"]
                    assert "工具调用" not in body["error"]
                else:
                    assert body["error"].startswith("工具调用标识被用于不同输入。")

                followup_args = shlex.split(body["receiptCommand"])[1:]
                looked_up = await asyncio.to_thread(run_cli, followup_args)
                assert looked_up.returncode == 0, looked_up.stdout + looked_up.stderr
                assert json.loads(looked_up.stdout) == first_receipt

    asyncio.run(exercise())


@pytest.mark.parametrize("language", ["en-US", "zh-CN"])
def test_live_cli_asset_import_verifies_content_on_cross_turn_replay(tmp_path, language):
    import asyncio
    import tempfile
    from opendirector.agent.cli_transport import turn_environment
    from opendirector.agent.context import RunContext
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools
    from opendirector.domain.creation.commands import parse_command
    from opendirector.infrastructure.creation_projects import CreationProjects

    projects = CreationProjects(LocalProjects(tmp_path))
    project_id, session = uuid4(), str(uuid4())
    projects.execute(parse_command(dict(
        commandId=uuid4(), projectId=project_id, type="project.create", payload={"name": "Import replay"},
    )), source="ui")
    projects.open(project_id, session)
    business = AgentTools(projects, None, ModelConfigs(tmp_path))
    queue: asyncio.Queue = asyncio.Queue()

    async def exercise():
        op_id = str(uuid4())

        async def run_turn(name, content):
            work = tmp_path / name
            work.mkdir()
            (work / "clip.txt").write_text(content)
            run = RunContext(runtime="codex", project_id=project_id, turn_id=uuid4(), session=session,
                             directory=tmp_path, config=None, messages=[], selected_skills=[])
            gateway = ToolGateway(business, run)
            gateway.execution_directory = work
            with tempfile.TemporaryDirectory(prefix="od-cli-import-") as sock_dir:
                async with turn_environment(work, gateway, queue, Path(sock_dir)) as env:
                    run_env = {**env, "OPENDIRECTOR_LANGUAGE": language}
                    return await asyncio.to_thread(subprocess.run,
                        [sys.executable, "-m", "opendirector.cli", "--project", str(project_id),
                         "--operation-id", op_id, "asset", "import", "clip.txt", "--kind", "text"],
                        cwd=str(work), env=run_env, capture_output=True, text=True, timeout=60)

        first = await run_turn("first", "same bytes")
        assert first.returncode == 0, first.stdout + first.stderr
        first_receipt = json.loads(first.stdout)
        replay = await run_turn("second", "same bytes")
        assert replay.returncode == 0, replay.stdout + replay.stderr
        assert json.loads(replay.stdout) == first_receipt
        assert len(projects.snapshot(project_id).assets) == 1

        conflict = await run_turn("third", "changed bytes")
        assert conflict.returncode == 1, conflict.stdout + conflict.stderr
        body = json.loads(conflict.stdout)
        expected_cmd = f"opendirector receipt show {op_id}"
        assert body["code"] == "command_conflict"
        assert body["receiptCommand"] == expected_cmd
        assert expected_cmd in body["guidance"]
        if language == "en-US":
            assert expected_cmd in body["error"]
            assert "工具调用" not in body["error"]
        else:
            assert body["error"].startswith("工具调用标识被用于不同输入。")
        assert len(projects.snapshot(project_id).assets) == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("first_transport", ["http", "live"])
def test_asset_import_same_operation_id_conflicts_across_transports(tmp_path, monkeypatch, capsys, first_transport):
    import asyncio
    import tempfile
    from opendirector.agent.cli_transport import turn_environment
    from opendirector.agent.context import RunContext
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools
    from opendirector.domain.creation.commands import parse_command
    from opendirector.infrastructure.creation_projects import CreationProjects

    local = LocalProjects(tmp_path)
    projects = CreationProjects(local)
    project_id, session = uuid4(), str(uuid4())
    projects.execute(parse_command(dict(
        commandId=uuid4(), projectId=project_id, type="project.create", payload={"name": "Import transports"},
    )), source="ui")
    projects.open(project_id, session)
    business = AgentTools(projects, None, ModelConfigs(tmp_path))
    queue: asyncio.Queue = asyncio.Queue()
    work = tmp_path / "live"
    work.mkdir()
    file = work / "clip.txt"
    file.write_text("same bytes")
    op_id = str(uuid4())

    api = TestClient(create_app(local), headers={
        "X-OpenDirector-Request": "1", "X-OpenDirector-Session": session,
    })
    original_client = httpx.Client

    def forward(request):
        response = api.request(request.method, request.url.path, headers=dict(request.headers), content=request.read())
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs:
                        original_client(**kwargs, transport=httpx.MockTransport(forward)))
    monkeypatch.delenv("OPENDIRECTOR_AGENT_SOCKET", raising=False)
    monkeypatch.delenv("OPENDIRECTOR_AGENT_HOST", raising=False)
    monkeypatch.setenv("OPENDIRECTOR_LANGUAGE", "en-US")

    def run_http():
        monkeypatch.setattr(sys, "argv", [
            "opendirector", "--project", str(project_id), "--session", session, "--operation-id", op_id,
            "asset", "import", str(file), "--kind", "text",
        ])
        code = 0
        try:
            cli.main()
        except SystemExit as exited:
            code = exited.code
        return code, capsys.readouterr().out

    def run_live():
        async def exercise():
            run = RunContext(runtime="codex", project_id=project_id, turn_id=uuid4(), session=session,
                             directory=tmp_path, config=None, messages=[], selected_skills=[])
            gateway = ToolGateway(business, run)
            gateway.execution_directory = work
            with tempfile.TemporaryDirectory(prefix="od-cli-import-") as sock_dir:
                async with turn_environment(work, gateway, queue, Path(sock_dir)) as env:
                    return await asyncio.to_thread(subprocess.run,
                        [sys.executable, "-m", "opendirector.cli", "--project", str(project_id),
                         "--operation-id", op_id, "asset", "import", "clip.txt", "--kind", "text"],
                        cwd=str(work), env={**env, "OPENDIRECTOR_LANGUAGE": "en-US"},
                        capture_output=True, text=True, timeout=60)
        return asyncio.run(exercise())

    if first_transport == "http":
        first_code, first_output = run_http()
        assert first_code == 0, first_output
        assert json.loads(first_output)["status"] == "applied"
        second = run_live()
        assert second.returncode == 1, second.stdout + second.stderr
        conflict = json.loads(second.stdout)
    else:
        first = run_live()
        assert first.returncode == 0, first.stdout + first.stderr
        assert json.loads(first.stdout)["status"] == "applied"
        second_code, second_output = run_http()
        assert second_code == 1, second_output
        conflict = json.loads(second_output)
    assert conflict["code"] == "command_conflict"
    assert len(projects.snapshot(project_id).assets) == 1


@pytest.mark.parametrize("transport", ["live", "http"])
def test_asset_import_replay_after_asset_delete(tmp_path, monkeypatch, capsys, transport):
    import asyncio
    import tempfile
    from opendirector.agent.cli_transport import turn_environment
    from opendirector.agent.context import RunContext
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools
    from opendirector.application.creation.creation_history import CreationHistory
    from opendirector.domain.creation.commands import parse_command
    from opendirector.infrastructure.creation_projects import CreationProjects

    local = LocalProjects(tmp_path)
    projects = CreationProjects(local)
    project_id, session = uuid4(), str(uuid4())
    projects.execute(parse_command(dict(
        commandId=uuid4(), projectId=project_id, type="project.create", payload={"name": "Delete replay"},
    )), source="ui")
    projects.open(project_id, session)
    business = AgentTools(projects, None, ModelConfigs(tmp_path))
    queue: asyncio.Queue = asyncio.Queue()
    work = tmp_path / "work"
    work.mkdir()
    clip = work / "clip.txt"
    clip.write_text("same bytes")
    op_id = str(uuid4())

    api = TestClient(create_app(local), headers={
        "X-OpenDirector-Request": "1", "X-OpenDirector-Session": session,
    })
    original_client = httpx.Client

    def forward(request):
        response = api.request(request.method, request.url.path, headers=dict(request.headers), content=request.read())
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs:
                        original_client(**kwargs, transport=httpx.MockTransport(forward)))
    monkeypatch.delenv("OPENDIRECTOR_AGENT_SOCKET", raising=False)
    monkeypatch.delenv("OPENDIRECTOR_AGENT_HOST", raising=False)
    monkeypatch.setenv("OPENDIRECTOR_LANGUAGE", "en-US")

    def run_http():
        monkeypatch.setattr(sys, "argv", [
            "opendirector", "--project", str(project_id), "--session", session, "--operation-id", op_id,
            "asset", "import", str(clip), "--kind", "text",
        ])
        code = 0
        try:
            cli.main()
        except SystemExit as exited:
            code = exited.code
        return code, capsys.readouterr().out

    def run_live():
        async def exercise():
            run = RunContext(runtime="codex", project_id=project_id, turn_id=uuid4(), session=session,
                             directory=tmp_path, config=None, messages=[], selected_skills=[])
            gateway = ToolGateway(business, run)
            gateway.execution_directory = work
            with tempfile.TemporaryDirectory(prefix="od-cli-import-") as sock_dir:
                async with turn_environment(work, gateway, queue, Path(sock_dir)) as env:
                    return await asyncio.to_thread(subprocess.run,
                        [sys.executable, "-m", "opendirector.cli", "--project", str(project_id),
                         "--operation-id", op_id, "asset", "import", "clip.txt", "--kind", "text"],
                        cwd=str(work), env={**env, "OPENDIRECTOR_LANGUAGE": "en-US"},
                        capture_output=True, text=True, timeout=60)
        return asyncio.run(exercise())

    def run():
        if transport == "http":
            return run_http()
        result = run_live()
        return result.returncode, result.stdout

    first_code, first_output = run()
    assert first_code == 0, first_output
    first_receipt = json.loads(first_output)
    assert first_receipt["status"] == "applied"
    asset_id = next(item["id"] for item in first_receipt["changed"] if item["objectType"] == "asset")
    asset = next(item for item in projects.snapshot(project_id).assets if str(item.id) == asset_id)
    history = CreationHistory(projects)
    preview = history.delete_preview(project_id, [asset.id], clear_history=False)
    assert preview["canDelete"]
    deleted = projects.execute(parse_command({
        "type": "asset.delete", "commandId": uuid4(), "projectId": project_id,
        "payload": {"assetIds": [asset.id], "clearHistory": False},
        "expectedVersions": [{"objectType": "asset", "id": asset.id, "revision": asset.revision}],
        "expectedPreview": preview["fingerprint"],
    }), session=session)
    assert deleted.status == "applied"
    assert not projects.snapshot(project_id).assets

    replay_code, replay_output = run()
    assert replay_code == 0, replay_output
    assert json.loads(replay_output) == first_receipt
    assert not projects.snapshot(project_id).assets

    clip.write_text("changed bytes")
    conflict_code, conflict_output = run()
    assert conflict_code == 1, conflict_output
    body = json.loads(conflict_output)
    assert body["code"] == "command_conflict"
    if transport == "live":
        assert body["receiptCommand"] == f"opendirector receipt show {op_id}"
    assert not projects.snapshot(project_id).assets


def test_cli_main_preserves_http_duplicate_project_id_command_conflict_message(tmp_path, monkeypatch, capsys):
    local = LocalProjects(tmp_path)
    api = TestClient(create_app(local), headers={"X-OpenDirector-Request": "1"})
    original_client = httpx.Client

    def forward(request):
        response = api.request(request.method, request.url.path, headers=dict(request.headers), content=request.read())
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs:
                        original_client(**kwargs, transport=httpx.MockTransport(forward)))
    monkeypatch.delenv("OPENDIRECTOR_AGENT_SOCKET", raising=False)
    monkeypatch.delenv("OPENDIRECTOR_AGENT_HOST", raising=False)
    monkeypatch.setenv("OPENDIRECTOR_LANGUAGE", "en-US")

    project_id = str(uuid4())
    monkeypatch.setattr(sys, "argv", ["opendirector", "--project", project_id, "project", "create", "--name", "First"])
    with pytest.raises(SystemExit) as created:
        cli.main()
    assert created.value.code == 0
    capsys.readouterr()

    monkeypatch.setattr(sys, "argv", ["opendirector", "--project", project_id, "project", "create", "--name", "Duplicate"])
    with pytest.raises(SystemExit) as exited:
        cli.main()
    assert exited.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"error": "This project ID is already in use.", "code": "command_conflict"}


def _mock_live_client(monkeypatch, **attrs):
    client = Mock(live=True, opened=False, operation_id=None, **attrs)

    def build(_project, _url, _session, operation_id, take_over=False):
        client.operation_id = operation_id
        return client

    monkeypatch.setattr(cli, 'Client', build)
    return client


def test_agent_voice_commands_forward_operation_id(tmp_path, monkeypatch):
    model = str(uuid4())
    op_id = uuid4()
    recording = tmp_path / 'take.wav'
    recording.write_bytes(b'audio')
    client = _mock_live_client(monkeypatch)
    client.call.return_value = {'voiceId': 'v-1', 'connectionId': 'scope'}
    runner = CliRunner()
    res_create = runner.invoke(cli.app, ['--operation-id', str(op_id), 'voice', 'create', str(recording),
                                         '--model', model, '--connection', 'scope', '--name', 'Voice'])
    assert res_create.exit_code == 0, res_create.output
    client.call.assert_called_once_with(
        'voice_create',
        {'modelConfigId': model, 'connectionId': 'scope', 'name': 'Voice', 'path': str(recording.resolve())},
        identity=op_id,
    )
    client.call.reset_mock()
    res_delete = runner.invoke(cli.app, ['--operation-id', str(op_id), 'voice', 'delete', 'v-1',
                                         '--model', model, '--connection', 'scope'])
    assert res_delete.exit_code == 0, res_delete.output
    client.call.assert_called_once_with(
        'voice_delete',
        {'modelConfigId': model, 'connectionId': 'scope', 'voiceId': 'v-1'},
        identity=op_id,
    )


@pytest.mark.parametrize('has_operation_id', [False, True], ids=['absent', 'none'])
def test_cli_reads_accept_clients_without_identity_support(capsys, has_operation_id):
    from types import SimpleNamespace

    identity = uuid4()
    seen = []
    models = [{'id': str(identity), 'modelId': 'example', 'kind': 'video', 'url': 'http://model.test'}]

    def call(name, arguments):
        seen.append(name)
        return {'project': {'project': {'id': str(identity)}}, 'models': models}

    def query(kind, *, objectId):
        seen.append(kind)
        return {'id': objectId, 'kind': 'text', 'revision': 1, 'width': 320, 'height': 180,
                'binding': {'role': 'empty'}}

    def read_models():
        seen.append('models')
        return models

    client = SimpleNamespace(command='', live=True, call=call, query=query, models=read_models)
    if has_operation_id:
        client.operation_id = None
    context = SimpleNamespace(command_path='read', obj=client)
    for command, arguments in [
        (cli.project_show, {}),
        (cli.project_show, {'summary': True}),
        (cli.project_show, {'view': 'summary', 'item_id': [identity]}),
        (cli.timeline_export, {'editor_id': identity, 'revision': 1, 'output': Path('timeline.zip')}),
        (cli.motion_skills, {}),
        (cli.motion_skill_read, {'name': 'motion-director'}),
        (cli.motion_scene, {'editor_id': identity}),
        (cli.motion_inspect, {'editor_id': identity}),
        (cli.model_availability, {}),
        (cli.model_list, {}),
        (cli.model_show, {'selector': str(identity)}),
        (cli.asset_download, {'id': identity, 'revision': 1, 'output': Path('original.mp4')}),
        (cli.text_show, {'id': identity}),
        (cli.job_show, {'job_id': identity}),
        (cli.query, {'kind': 'object.get', 'object_id': identity}),
        (cli.voice_list, {'model': identity}),
    ]:
        before = len(seen)
        command(context, **arguments)
        assert len(seen) == before + 1
        assert json.loads(capsys.readouterr().out)


def test_client_read_methods_omit_unspecified_identity():
    from types import SimpleNamespace

    seen = []

    def call(name, arguments):
        seen.append((name, arguments))
        return {'project': {}, 'models': []}

    client = SimpleNamespace(live=True, call=call)
    assert cli.Client.models(client) == []
    assert cli.Client.snapshot(client) == {}
    assert cli.Client.query(client, 'object.get', objectId='object') == {'project': {}, 'models': []}
    assert seen == [('read_project', {}), ('read_project', {}),
                    ('query', {'type': 'object.get', 'objectId': 'object'})]


def test_agent_reads_forward_operation_id(monkeypatch):
    op_id = uuid4()
    item_id = uuid4()
    job_id = uuid4()
    client = _mock_live_client(monkeypatch)
    client.call.return_value = []
    client.models.return_value = [{'id': str(uuid4()), 'modelId': 'm1', 'kind': 'video', 'url': 'http://x'}]
    client.query.side_effect = lambda kind, **kw: (
        {'id': str(item_id), 'kind': 'text', 'revision': 1, 'width': 320, 'height': 180, 'binding': {'role': 'empty'}}
        if kind == 'object.get' else {'job': {'id': str(job_id), 'status': 'running'}}
    )
    runner = CliRunner()
    assert runner.invoke(cli.app, ['--operation-id', str(op_id), 'model', 'availability']).exit_code == 0
    client.call.assert_called_once_with('model_availability', {'manual': False, 'refresh': False}, identity=op_id)
    assert runner.invoke(cli.app, ['--operation-id', str(op_id), 'model', 'local']).exit_code == 0
    client.call.assert_called_with('local_models', {}, identity=op_id)
    assert runner.invoke(cli.app, ['--operation-id', str(op_id), 'model', 'list']).exit_code == 0
    client.models.assert_called_with(identity=op_id)
    assert runner.invoke(cli.app, ['--operation-id', str(op_id), 'canvas', 'text', 'show', '--id', str(item_id)]).exit_code == 0
    client.query.assert_called_with('object.get', identity=op_id, objectId=str(item_id), revision=1)
    assert runner.invoke(cli.app, ['--operation-id', str(op_id), 'job', 'show', str(job_id)]).exit_code == 0
    client.query.assert_called_with('job.get', identity=op_id, objectId=str(job_id))
    assert runner.invoke(cli.app, ['--operation-id', str(op_id), 'motion', 'skills']).exit_code == 0
    client.call.assert_called_with('motion_skills', {}, identity=op_id)
    assert runner.invoke(cli.app, ['--operation-id', str(op_id), 'motion', 'skill-read', 'motion-director']).exit_code == 0
    client.call.assert_called_with('motion_skill_read', {'name': 'motion-director'}, identity=op_id)
    assert runner.invoke(cli.app, ['--operation-id', str(op_id), 'motion', 'scene', '--editor-id', str(item_id)]).exit_code == 0
    client.call.assert_called_with('motion_scene',
        {'editorId': str(item_id), 'includeSource': False, 'scriptOffset': 0, 'scriptLimit': 65536}, identity=op_id)
    assert runner.invoke(cli.app, ['--operation-id', str(op_id), 'motion', 'inspect', '--editor-id', str(item_id)]).exit_code == 0
    client.call.assert_called_with('motion_inspect',
        {'editorId': str(item_id), 'includeImage': False, 'mobilePreview': False}, identity=op_id)


@pytest.mark.parametrize('command', ['receipt', 'generation'])
def test_dedicated_query_forwards_step_id(monkeypatch, command):
    client = _mock_live_client(monkeypatch)
    client.query.return_value = {'allReady': True}
    step_id, target = uuid4(), str(uuid4())
    args = ['receipt', 'show', target] if command == 'receipt' else ['generation', 'precheck', '--spec-id', target]
    result = CliRunner().invoke(cli.app, ['--operation-id', str(step_id), *args])
    assert result.exit_code == 0
    if command == 'receipt':
        client.query.assert_called_once_with('receipt.get', identity=step_id, objectId=target)
    else:
        client.query.assert_called_once_with('generation.precheck', identity=step_id, specIds=[target])


def test_motion_inspect_retry_preserves_relative_output_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    client = _mock_live_client(monkeypatch)
    client.call.return_value = {'ok': True}
    args = ['--operation-id', str(uuid4()), 'motion', 'inspect', '--editor-id', str(uuid4()), '--output-dir', 'sheets']
    runner = CliRunner()
    assert runner.invoke(cli.app, args).exit_code == 0
    first = client.call.call_args
    assert first.args[1]['outputDir'] == 'sheets'
    (tmp_path / 'sheets').mkdir()
    assert runner.invoke(cli.app, args).exit_code == 0
    assert client.call.call_args == first


@pytest.mark.parametrize('case', ['model_missing', 'wrong_kind', 'content_failure'])
def test_unsuccessful_composite_read_never_binds_operation_id(monkeypatch, case):
    client = _mock_live_client(monkeypatch)
    operation, item = uuid4(), uuid4()
    if case == 'model_missing':
        client.models.return_value = []
        command = ['model', 'show', 'missing-model']
    else:
        client.query.return_value = {
            'id': str(item), 'kind': 'image' if case == 'wrong_kind' else 'text', 'revision': 3,
            'width': 320, 'height': 180,
            'binding': {'role': 'material', 'objectRef': {'assetId': str(uuid4())}},
        }
        def failed_content(*args):
            raise ValueError('Cannot read complete Markdown')
        monkeypatch.setattr(cli, 'text_content', failed_content)
        command = ['canvas', 'text', 'show', '--id', str(item)]
    result = CliRunner().invoke(cli.app, ['--operation-id', str(operation), *command])
    assert result.exit_code != 0
    if case == 'model_missing':
        client.models.assert_called_once_with()
    else:
        client.query.assert_called_once_with('object.get', objectId=str(item))


def test_compression_task_forwards_explicit_operation_id(monkeypatch):
    client = _mock_live_client(monkeypatch)
    client.call.return_value = {'placement': 'placed'}
    operation, task = uuid4(), uuid4()
    result = CliRunner().invoke(cli.app, ['--operation-id', str(operation), 'video', 'compression-task',
                                          str(task), '--action', 'publish'])
    assert result.exit_code == 0
    client.call.assert_called_once_with('compression_task', {'taskId': str(task), 'action': 'publish'}, identity=operation)


@pytest.mark.parametrize('summary', [False, True])
def test_project_show_keeps_turn_references_and_step_identity(monkeypatch, summary):
    operation = uuid4()
    client = _mock_live_client(monkeypatch)
    references = [{'id': str(uuid4()), 'name': 'Selected source'}]
    client.call.return_value = {'project': {'project': {'id': str(uuid4())}}, 'turnReferences': references}
    result = CliRunner().invoke(cli.app, ['--operation-id', str(operation), 'project', 'show',
                                        *(['--summary'] if summary else [])])
    assert result.exit_code == 0, result.exception
    assert json.loads(result.output)['turnReferences'] == references
    client.call.assert_called_once_with('read_project', {}, identity=operation)


def test_asset_download_forwards_step_identity(monkeypatch):
    operation, asset = uuid4(), uuid4()
    client = _mock_live_client(monkeypatch)
    client.call.return_value = {'path': 'source.mp4'}
    result = CliRunner().invoke(cli.app, ['--operation-id', str(operation), 'asset', 'download',
        '--id', str(asset), '--revision', '1', '--output', 'source.mp4'])
    assert result.exit_code == 0, result.exception
    client.call.assert_called_once_with('asset_download',
        {'assetId': str(asset), 'revision': 1, 'path': 'source.mp4'}, identity=operation)


@pytest.mark.parametrize(('terminal', 'exit_code'), [('succeeded', 0), ('failed', 1)])
def test_agent_job_wait_uses_step_identity_only_for_successful_terminal_read(monkeypatch, terminal, exit_code):
    op_id, job_id = uuid4(), str(uuid4())
    client = _mock_live_client(monkeypatch)
    finished = {'jobs': [{'id': job_id, 'status': terminal}]}
    client.query.side_effect = [{'jobs': [{'id': job_id, 'status': 'running'}]}, finished]

    result = CliRunner().invoke(cli.app, ['--operation-id', str(op_id), 'job', 'wait', job_id])

    assert result.exit_code == exit_code, result.exception
    emitted = json.loads(result.output)
    assert emitted['jobs'] == finished['jobs']
    assert len(client.query.call_args_list) == 2
    assert all(item.args == ('job.status',) and item.kwargs['objectIds'] == [job_id] and item.kwargs['until'] == 'all'
               for item in client.query.call_args_list)
    if terminal == 'succeeded':
        client.call.assert_called_once_with(
            'query', {'type': 'job.status', 'objectIds': [job_id], 'waitSeconds': 0, 'until': 'all'}, identity=op_id,
        )
    else:
        client.call.assert_not_called()


@pytest.mark.parametrize(('arguments', 'body', 'tool'), [
    (['ask-user', '--file', '-'], {'questions': [{
        'id': 'duration', 'question': 'Duration?',
        'options': [{'id': '8s', 'label': '8 seconds (Recommended)', 'impact': 'Compact story'}],
    }]}, 'ask_user'),
    (['plan', 'save', '--file', '-'], {'summary': 'Inspect and write', 'steps': [
        {'content': 'Inspect media', 'kind': 'inspection'}, 'Write storyboard',
    ]}, 'update_plan'),
    (['plan', 'save', '--summary', '12 seconds', '--step', 'Write storyboard'], None, 'update_plan'),
    (['plan', 'complete-step', '--step', 'step-1', '--summary', 'Verified media'], None, 'complete_step'),
])
def test_ask_plan_commands_validate_and_forward_step_identity(monkeypatch, arguments, body, tool):
    from opendirector.agent.decisions import AskUserInput, CompleteStepInput, UpdatePlanInput
    client = _mock_live_client(monkeypatch)
    client.call.return_value = {'status': 'saved'}
    operation = uuid4()
    result = CliRunner().invoke(cli.app, ['--operation-id', str(operation), *arguments],
                                input=json.dumps(body) if body else None)
    assert result.exit_code == 0, (result.output, result.exception)
    assert json.loads(result.output) == {'status': 'saved'}
    model = {'ask_user': AskUserInput, 'update_plan': UpdatePlanInput, 'complete_step': CompleteStepInput}[tool]
    expected = body if body is not None else (
        {'summary': '12 seconds', 'steps': ['Write storyboard']} if tool == 'update_plan'
        else {'stepId': 'step-1', 'summary': 'Verified media'}
    )
    client.call.assert_called_once_with(tool, model.model_validate(expected).model_dump(mode='json'), identity=operation)
    client.request.assert_not_called()


@pytest.mark.parametrize('command', [['ask-user', '--file', '-'], ['plan', 'save', '--file', '-']])
def test_invalid_ask_plan_input_never_reaches_gateway(monkeypatch, command):
    client = _mock_live_client(monkeypatch)
    result = CliRunner().invoke(cli.app, command, input='{}')
    assert result.exit_code != 0
    client.call.assert_not_called()


def test_cli_version_is_local_unless_url_is_explicit(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENDIRECTOR_ROOT", str(tmp_path))
    monkeypatch.setenv("OPENDIRECTOR_DESKTOP_EXECUTABLE", "/test/OpenDirector")
    runner = CliRunner()
    local = runner.invoke(cli.app, ["version", "--json"])
    assert local.exit_code == 0, local.output
    assert json.loads(local.output)["installation"] == "desktop"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("args, language, expected, absent", [
    ([], "zh-CN", ["更新说明", "Timeline", "更新源码"], ["Release notes"]),
    (["--check"], "en-US", ["Available update", "1.0.0"], ["Timeline", "pip install"]),
    (["--dry-run"], "en-US", ["pip install -e ."], ["Timeline"]),
])
def test_cli_checks_the_local_installation_without_a_server(args, language, expected, absent, monkeypatch, tmp_path):
    monkeypatch.setenv("OPENDIRECTOR_ROOT", str(tmp_path))
    monkeypatch.setenv("OPENDIRECTOR_LANGUAGE", language)
    monkeypatch.delenv("OPENDIRECTOR_DESKTOP_EXECUTABLE", raising=False)
    monkeypatch.setattr("opendirector.updates._installation", lambda desktop: ("0.1.0", "source"))
    original = httpx.AsyncClient
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=[dict(
            tag_name="v1.0.0", draft=False, prerelease=False, assets=[],
            html_url="https://github.com/ThinkFlowLab/OpenDirector/releases/tag/v1.0.0",
            body="# Timeline\n\x1b]0;attack\x07")])

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs:
                        original(transport=httpx.MockTransport(handle), **kwargs))
    result = CliRunner().invoke(cli.app, ["update", *args], color=True)
    assert result.exit_code == 0, result.output
    assert all(item in result.output for item in expected)
    assert not any(item in result.output for item in [*absent, "\x1b", "\x07"])
    request, = requests
    assert request.url.host == "api.github.com"
    assert "authorization" not in request.headers


def test_cli_explicit_url_checks_server_without_project_context(monkeypatch, tmp_path):
    from opendirector.updates import Updates
    state = Updates(tmp_path).snapshot()
    state.update(current="0.1.2", platform="Linux x64", installation="pip", upgradeMethod="pip")
    original = httpx.Client
    requests = []

    def handle(request):
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={**state, "error": "limited"})
        return httpx.Response(200, json=state)

    monkeypatch.setattr(httpx, "Client", lambda **kwargs:
                        original(transport=httpx.MockTransport(handle), **kwargs))
    runner = CliRunner()
    session = str(uuid4())
    opts = ["--url", "http://server.test", "--session", session]
    version = runner.invoke(cli.app, [*opts, "version", "--json"])
    assert version.exit_code == 0, version.output
    assert json.loads(version.output) == dict(current="0.1.2", platform="Linux x64", installation="pip")
    update = runner.invoke(cli.app, [*opts, "update", "--json"])
    assert update.exit_code == 1
    assert json.loads(update.output)["error"] == "limited"
    assert [(request.method, request.url.path) for request in requests] == [
        ("GET", "/api/updates"), ("POST", "/api/updates/check")]
    assert all("X-OpenDirector-Session" not in request.headers for request in requests)


@pytest.mark.parametrize("change", [
    {"latest": None},
    {"compatible": None},
    {"releaseUrl": "https://github.com/ThinkFlowLab/OpenDirector/releases/tag/v0.0.1"},
    {"downloadUrl": "https://example.org/fake.dmg"},
])
def test_cli_rejects_invalid_remote_updates(monkeypatch, tmp_path, change):
    from opendirector.updates import Updates
    state = Updates(tmp_path).snapshot()
    state.update(current="0.1.2", latest="1.0.0", compatible="1.0.0", status="available",
                 releaseUrl="https://github.com/ThinkFlowLab/OpenDirector/releases/tag/v1.0.0")
    state.update(change)
    original = httpx.Client
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=state))
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original(transport=transport, **kwargs))
    result = CliRunner().invoke(cli.app, ["--url", "http://server.test", "update", "--json"])
    assert result.exit_code == 1
    assert json.loads(result.output) == {"error": "invalid"}


@pytest.mark.parametrize("kinds", [("video", "image", "image", "audio"), ("text", "video")])
def test_happywan_edit_preserves_mixed_canvas_references(kinds):
    client = Mock(operation_id=uuid4())
    client.models.return_value = [dict(id=str(uuid4()), kind='video', modelId='happywan',
                                       inputRules={'videoModes': ['edit', 'extend']})]
    items = [dict(id=str(uuid4()), kind=k) for k in kinds]
    client.snapshot.return_value = dict(project=dict(id=str(uuid4())), canvasItems=items)
    client.execute.return_value = dict(changed=[dict(objectType=k, revision=1, id=str(uuid4()))
                                                for k in ('canvas_item', 'generation_spec')])
    cli.video_create(Mock(obj=client), 'happywan', 'Change costumes', 7, 0, 0, video_operation='edit',
                     reference_item=[UUID(i['id']) for i in items])
    payload = client.execute.call_args.args[1]
    assert [r['source']['id'] for r in payload['references']] == [i['id'] for i in items]
    assert payload['spec']['parameters'] == {'videoMode': 'edit', 'durationSeconds': None}
