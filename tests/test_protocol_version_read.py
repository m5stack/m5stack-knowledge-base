"""The read value must stay attached to the requested revision across wording changes."""

import pytest

from tests.test_protocol_readback import SETUP
from tests.test_protocol_readback import probe as probe


@pytest.mark.parametrize("sample", ["4", "0x04", "5", "0x05"])
@pytest.mark.parametrize("verb", ["读到", "读回", "返回"])
@pytest.mark.parametrize("suffix", ["默认是多少", "默认方向是什么", "默认设置是多少"])
def test_firmware_context_never_supplies_the_next_revision(probe, sample, verb, suffix):
    packet = probe(SETUP, f"0xFD {verb} {sample}，这版固件设置的传感方向{suffix}？", limit=1)
    if sample in {"5", "0x05"}:
        assert "默认正向" in packet["results"][0]["snippet"]
    else:
        assert packet["outcome"] != "found"
