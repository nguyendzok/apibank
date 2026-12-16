import asyncio
import io
import threading
from typing import Optional

from PIL import Image


class CapchaProcessing:
    """
    Base class for capcha processing for self-implemented
    Examples:
    ```py
    class MyCapchaProcessing(CapchaProcessing):
        def process_image(self, img: bytes) -> str:
            return "my_text"
    ```
    """

    def __init__(self):
        return

    def process_image(self, img: bytes) -> str:
        """
        Process image and return text

        Args:
            img (bytes): image input as bytes

        Returns:
            success (str): text from image
        """
        raise NotImplementedError("process_image is not implemented")

    async def process_image_async(self, img: bytes) -> str:
        """
        Async process image and return text

        Args:
            img (bytes): image input as bytes

        Returns:
            success (str): text from image
        """
        raise NotImplementedError("process_image_async is not implemented")


class CapchaOCR(CapchaProcessing):
    """
    Onnx based OCR for capcha processing
    https://pypi.org/project/mb-capcha-ocr/

    Args:
        model_path (str, optional): path to a model file
    """

    def __init__(self, model_path: Optional[str] = None):
        super().__init__()
        # Keep module import/client creation cheap on serverless platforms.
        # ONNX is only needed when an actual captcha must be decoded.
        self.model_path = model_path
        self._model = None
        self._model_lock = threading.Lock()
        # The default OCR object is shared by warm workers. Serialize calls so
        # concurrent requests do not start overlapping CPU-heavy inferences.
        self._predict_lock = threading.Lock()

    @property
    def model(self):
        if self._model is None:
            with self._model_lock:
                if self._model is None:
                    from mb_capcha_ocr import OcrModel

                    self._model = OcrModel(self.model_path)
        return self._model

    def process_image(self, img: bytes) -> str:
        """
        Process image and return text

        Args:
            img (bytes): image input as bytes

        Returns:
            success (str): text from image
        """
        image = Image.open(io.BytesIO(img))
        with self._predict_lock:
            return self.model.predict(image)

    async def process_image_async(self, img: bytes) -> str:
        """
        Async process image and return text

        Args:
            img (bytes): image input as bytes

        Returns:
            success (str): text from image
        """
        return await asyncio.to_thread(self.process_image, img)
