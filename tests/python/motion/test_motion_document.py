from uuid import uuid4

import pytest

pytestmark = pytest.mark.cpu

from opendirector.domain.creation.assets import AssetRef
from opendirector.domain.creation.canvas import EditorBinding, EditorRef, MotionCanvasItem
from opendirector.domain.creation.editors import (
    EditorInputConnection,
    MotionChatMessageRecord,
    MotionChatToolRecord,
    MotionData,
    MotionDocument,
    MotionInputRef,
    MotionWebClipOverride,
    MotionWebDoc,
    MotionWebTheme,
)


def test_motion_document_and_canvas_item_validate():
    project_id = uuid4()
    doc_id = uuid4()
    item_id = uuid4()
    doc = MotionDocument(
        id=doc_id,
        projectId=project_id,
        kind='motion',
        data=MotionData(
            width=1280,
            height=720,
            fps=30,
            duration=8.0,
            presetId='annual-showcase',
            web=MotionWebDoc(
                html='<h1 data-clip-id="hero" data-track="text">Hello</h1>',
                css='.hero { color: var(--ink); }',
            ),
        ),
    )
    item = MotionCanvasItem(
        id=item_id,
        projectId=project_id,
        kind='motion',
        title='Motion 1',
        binding=EditorBinding(role='editor', objectRef=EditorRef(id=doc.id, kind='motion')),
    )
    assert item.binding.objectRef.kind == 'motion'
    assert doc.data.web is not None
    assert doc.data.presetId == 'annual-showcase'


def test_motion_rejects_odd_dimensions_and_duplicate_input_ids():
    with pytest.raises(ValueError, match='even'):
        MotionData(width=1281, height=720)
    img_ref = AssetRef(
        assetId=uuid4(),
        revision=1,
        fingerprint='sha256:' + 'a' * 64,
        kind='image',
    )
    with pytest.raises(ValueError, match='motion input IDs'):
        MotionData(
            inputs=(
                MotionInputRef(id='dup-slot', title='A', asset=img_ref),
                MotionInputRef(id='dup-slot', title='B', asset=img_ref),
            ),
        )


def test_motion_accepts_text_image_video_audio_assembly_connections_and_rejects_file():
    project_id = uuid4()
    doc_id = uuid4()
    img_ref = AssetRef(
        assetId=uuid4(),
        revision=1,
        fingerprint='sha256:' + 'a' * 64,
        kind='image',
    )
    txt_ref = AssetRef(
        assetId=uuid4(),
        revision=1,
        fingerprint='sha256:' + 'b' * 64,
        kind='text',
    )
    vid_ref = AssetRef(
        assetId=uuid4(),
        revision=1,
        fingerprint='sha256:' + 'c' * 64,
        kind='video',
    )
    doc = MotionDocument(
        id=doc_id,
        projectId=project_id,
        kind='motion',
        inputConnections=(
            EditorInputConnection(id=uuid4(), sourceId=uuid4(), slotId='slot-img', asset=img_ref),
            EditorInputConnection(id=uuid4(), sourceId=uuid4(), slotId='slot-txt', asset=txt_ref),
            EditorInputConnection(id=uuid4(), sourceId=uuid4(), slotId='slot-vid', asset=vid_ref),
        ),
        data=MotionData(
            inputs=(
                MotionInputRef(id='slot-img', title='Hero Image', asset=img_ref),
                MotionInputRef(id='slot-txt', title='Script', asset=txt_ref),
                MotionInputRef(id='slot-vid', title='AI Video Clip', asset=vid_ref),
            ),
        ),
    )
    assert len(doc.data.inputs) == 3

    file_ref = AssetRef(
        assetId=uuid4(),
        revision=1,
        fingerprint='sha256:' + 'd' * 64,
        kind='file',
    )
    with pytest.raises(ValueError, match='text, image, video, or audio'):
        MotionInputRef(id='slot-file', title='Font', asset=file_ref)


def test_motion_audio_mix_volume_bounds():
    default_dump = MotionData().model_dump(mode='json')
    assert 'audioVolume' not in default_dump
    assert 'videoAudioVolume' not in default_dump
    ok = MotionData(audioVolume=0.85, videoAudioVolume=0.3)
    assert ok.audioVolume == 0.85
    assert ok.videoAudioVolume == 0.3
    dumped = ok.model_dump(mode='json')
    assert dumped['audioVolume'] == 0.85
    assert dumped['videoAudioVolume'] == 0.3
    with pytest.raises(ValueError):
        MotionData(audioVolume=-0.1)
    with pytest.raises(ValueError):
        MotionData(videoAudioVolume=2.5)


def test_motion_local_system_fonts_discovery():
    from opendirector.media.system_fonts import list_local_system_fonts

    fonts = list_local_system_fonts()
    assert isinstance(fonts, tuple)
    assert len(fonts) > 0
    assert all('family' in f and 'category' in f for f in fonts)


def test_motion_web_doc_theme_and_clip_overrides_validate():
    web = MotionWebDoc(
        version=1,
        baseWidth=1920,
        baseHeight=1080,
        theme=MotionWebTheme(
            background='#090E1A',
            backgroundGradientTo='#131D35',
            accentColor='#E0B354',
            textColor='#F4F7FC',
            surfaceColor='#141F38',
            borderColor='#28395E',
        ),
        html='<h1 data-clip-id="hero" data-track="text" data-editable="text" data-start="0.2">2026</h1>',
        css='.hero { font-size: 160px; color: var(--ink); }',
        script='ctx.setCounter("#kpi", 0, 100, 0.2, 1.0);',
        overrides={
            'hero': MotionWebClipOverride(
                text='2027 Launch',
                dx=42.5,
                dy=-18.0,
                scale=1.25,
                rotation=4.5,
                start=0.4,
                end=4.8,
                enterEffect='flip-3d',
                exitEffect='blur-out',
                loopEffect='shimmer',
                fit='cover',
                locked=False,
            )
        },
    )
    data = MotionData(width=1920, height=1080, fps=30, duration=8.0, web=web)
    dumped = data.model_dump(mode='json')
    assert dumped['web']['version'] == 1
    assert dumped['web']['theme']['accentColor'] == '#E0B354'
    assert dumped['web']['overrides']['hero']['text'] == '2027 Launch'
    assert dumped['web']['overrides']['hero']['scale'] == 1.25
    assert dumped['web']['overrides']['hero']['enterEffect'] == 'flip-3d'
    assert MotionData.model_validate(dumped) == data

    with pytest.raises(ValueError):
        MotionWebClipOverride(scale=10.0)
    with pytest.raises(ValueError):
        MotionWebClipOverride(enterEffect='invalid-fx')


def test_motion_chat_history_persists_and_omits_when_empty():
    empty_dump = MotionData().model_dump(mode='json')
    assert 'chatHistory' not in empty_dump

    data = MotionData(
        width=1920,
        height=1080,
        fps=30,
        duration=12.0,
        chatHistory=(
            MotionChatMessageRecord(
                id='u-1',
                role='user',
                text='做一个像素风科普动效',
                referenceName='ref.png',
                status='complete',
            ),
            MotionChatMessageRecord(
                id='a-1',
                role='assistant',
                text='已生成像素风科普动效。',
                tools=(
                    MotionChatToolRecord(
                        id='tc-1',
                        name='generate_image',
                        status='complete',
                        summary='1024x1024 transparent',
                        result='{"ok": true, "url": "/api/creation/motion/generated-assets/demo.png"}',
                    ),
                ),
                modelName='gpt-5.6-luna',
                sceneUpdated=True,
                status='complete',
            ),
        ),
    )
    dumped = data.model_dump(mode='json')
    assert len(dumped['chatHistory']) == 2
    assert dumped['chatHistory'][0]['referenceName'] == 'ref.png'
    assert dumped['chatHistory'][1]['tools'][0]['name'] == 'generate_image'
    assert dumped['chatHistory'][1]['sceneUpdated'] is True
    assert MotionData.model_validate(dumped) == data


def test_motion_web_clip_override_lane_persists_and_validates():
    from opendirector.application.motion.motion_web_edit import _sanitize_override

    data = MotionData(
        width=1920,
        height=1080,
        fps=30,
        duration=8.0,
        web=MotionWebDoc(
            html='<div data-clip-id="t1" data-track="text">Hello</div><div data-clip-id="v1" data-track="video"></div>',
            css='',
            overrides={
                't1': MotionWebClipOverride(lane=1, start=0.2, end=4.0),
                'v1': MotionWebClipOverride(lane=0, start=0.0, end=8.0),
            },
        ),
    )
    dumped = data.model_dump(mode='json')
    assert dumped['web']['overrides']['v1']['lane'] == 0
    assert dumped['web']['overrides']['t1']['lane'] == 1
    assert MotionData.model_validate(dumped) == data

    with pytest.raises(ValueError):
        MotionWebClipOverride(lane=-1)
    with pytest.raises(ValueError):
        MotionWebClipOverride(lane=201)

    assert _sanitize_override({'lane': 3})['lane'] == 3
    assert _sanitize_override({'lane': -5})['lane'] == 0
    assert _sanitize_override({'lane': 999})['lane'] == 200
