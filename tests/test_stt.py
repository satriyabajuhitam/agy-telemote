from src import stt

def test_is_model_loaded_initially_false():
    # When no model is loaded, it should return False
    stt._model_instance = None
    assert stt.is_model_loaded() is False

def test_is_model_loaded_when_loaded():
    try:
        class DummyModel:
            pass

        stt._model_instance = DummyModel()
        assert stt.is_model_loaded() is True
    finally:
        stt._model_instance = None
        assert stt.is_model_loaded() is False

def test_unload_model_resets_loaded_flag():
    class DummyModel:
        pass

    stt._model_instance = DummyModel()
    assert stt.is_model_loaded() is True
    stt._unload_model()
    assert stt.is_model_loaded() is False
    assert stt._model_instance is None


def test_unload_model_when_already_none():
    stt._model_instance = None
    stt._unload_model()
    assert stt.is_model_loaded() is False

