from PIL import Image

from apps.generation.comfyui import ComfyUIProvider


class FakeUploadResponse:
    def __init__(self, name):
        self.name = name

    def raise_for_status(self):
        pass

    def json(self):
        return {'name': self.name}


class CapturingUploadClient:
    def __init__(self):
        self.uploaded_names = []

    def post(self, url, files):
        filename = files['image'][0]
        self.uploaded_names.append(filename)
        return FakeUploadResponse(filename)


class CapturingComfyUIProvider(ComfyUIProvider):
    def __init__(self):
        super().__init__(base_url='http://testserver')
        self.workflow = None

    def _upload_image(self, image):
        return 'uploaded.png'

    def _queue_prompt(self, workflow):
        self.workflow = workflow
        raise RuntimeError('stop after workflow build')


def _workflow_class_types(workflow):
    return {node['class_type'] for node in workflow.values()}


def test_upload_image_uses_unique_names_to_avoid_concurrent_collisions():
    provider = ComfyUIProvider(base_url='http://testserver')
    provider.client = CapturingUploadClient()
    image = Image.new('RGB', (8, 8), 'white')

    first_name = provider._upload_image(image)
    second_name = provider._upload_image(image)

    assert first_name != second_name
    assert provider.client.uploaded_names == [first_name, second_name]
    assert all(name.endswith('.png') for name in provider.client.uploaded_names)


def test_rgb_transparent_composite_falls_back_to_rmbg_workflow():
    provider = CapturingComfyUIProvider()
    template = Image.new('RGB', (512, 512), 'white')
    transparent_without_alpha = Image.new('RGB', (256, 256), 'white')

    try:
        provider.composite_pod_image_from_transparent(
            template,
            transparent_without_alpha,
            x=10,
            y=20,
            width=200,
            height=220,
        )
    except RuntimeError as exc:
        assert str(exc) == 'stop after workflow build'

    class_types = _workflow_class_types(provider.workflow)
    assert 'RMBG' in class_types
    assert 'ImageToMask' not in class_types


def test_rgba_transparent_composite_uses_local_pil_without_comfyui_queue():
    provider = CapturingComfyUIProvider()
    template = Image.new('RGB', (512, 512), 'white')
    transparent_with_alpha = Image.new('RGBA', (256, 256), (255, 255, 255, 0))
    for px in range(64, 192):
        for py in range(64, 192):
            transparent_with_alpha.putpixel((px, py), (255, 0, 0, 255))

    result = provider.composite_pod_image_from_transparent(
        template,
        transparent_with_alpha,
        x=10,
        y=20,
        width=200,
        height=220,
    )

    assert provider.workflow is None
    assert result.metadata['workflow'] == 'pod_composite_from_transparent_pil'
    assert result.images[0].size == template.size
    assert result.images[0].mode == 'RGB'
    assert result.images[0].getpixel((0, 0)) == (255, 255, 255)
    assert result.images[0].getpixel((110, 130))[0] > 200
    assert result.images[0].getpixel((110, 130))[1] < 80
