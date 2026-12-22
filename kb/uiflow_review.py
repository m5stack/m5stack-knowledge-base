"""Visible review flags for specific UIFlow2 declarations, keyed by served bytes.

Keep only the warning and line range from the authorized file. Never project
a counterpart's text, path, asset identity, or an inferred replacement value.
"""

# File SHA-256 -> (method, declaration, last supporting line, review category)
_REVIEWED = {
    # The parameter names disagree within each edition. Neither translation
    # resolves the discrepancy, so these are deliberately absent from _PAIRS.
    "14e9ed8a165ede464deffa893dac9819947d3fef6d8388a655eb19c275e36596": (
        ("VibratorHAT.set_duty", 70, 74, "conflict"),
    ),
    "def28dba8a4606896a7f2e97cdd7c03d1dd80c1b7aa84c3933484b36fdd3867d": (
        ("VibratorHAT.set_duty", 70, 74, "conflict"),
    ),
    "848d032f75e765bb265976c3b10bdd4ab9a8a0b96ac73995d5407e02ae95041d": (
        ("QRCodeModule.set_continuous_decode_delay", 321, 325, "conflict"),
    ),
    "51fa4ec59a27532a9b585f62b4349f74a9d4256db4b9db5aeedeb4c154afa182": (
        ("QRCodeModule.set_continuous_decode_delay", 321, 325, "conflict"),
    ),
    "4f9c11b330fd7d503c41b86f15b322d75ca9a64e333b01f8c12865e83b2d0330": (
        ("ATOMGPSBase.get_latitude", 134, 137, "conflict"),
        ("ATOMGPSBase.get_longitude", 144, 147, "conflict"),
    ),
    "3a87cbc3a6d50e932bc3753a035a89b63376bdd4cddc11b861e040ddc64948db": (
        ("M5Line.set_line_color", 108, 112, "conflict"),
    ),
    "3f8586d5e2e6e6e2c98c4f79eb87d8952df380ebba57270661ed799b3d03149f": (
        ("M5Chart.set_style_border_width", 290, 294, "omitted_qualifier"),
    ),
    "7badbb952cedc060cada2662421f57784d88ff5003155289ec38e78b6bae57c8": (
        ("M5Slider.set_bg_grad_color", 229, 233, "omitted_qualifier"),
    ),
    "fe7d0cfc185557bcc6f7c9451f5b3bc8edc16fd1b10b33a67feab7e17381bd39": (
        ("LoRa.set_freq", 169, 173, "omitted_range"),
    ),
    "c0646bfe4c7effe10d18f6da8b9915c369ecf77ab8e02622eb46c52a84589bbd": (
        ("LoRa868V12Module.set_freq", 140, 144, "omitted_range"),
    ),
    "8037a3a46403942d33175e81401b36ddd465eb49219e9c267f78bb298a932d23": (
        ("AtomicQRCodeBase.set_decode_continuous", 369, 372, "uncertain_rendering"),
    ),
    "1ecaee9829e5e3ce51af025581bebe7c768bfb04e2e891e12f3d15c9af138886": (
        ("AtomicQRCodeBase.set_decode_continuous", 369, 372, "uncertain_rendering"),
    ),
}


# A verified English digest is useful only if it is already an authorized hit.
_PAIRS = {
    "4f9c11b330fd7d503c41b86f15b322d75ca9a64e333b01f8c12865e83b2d0330": "50cb391297e2b2d53abda73a2f407afb8210cdcdd97e507280363597f3c1402f",
    "3a87cbc3a6d50e932bc3753a035a89b63376bdd4cddc11b861e040ddc64948db": "09cf35eb30dce6de9e4157624fc08395c90c076ba0d095e5ebae96f7c7ab23be",
    "3f8586d5e2e6e6e2c98c4f79eb87d8952df380ebba57270661ed799b3d03149f": "8a14fb32bf9e23723a5da0ab244be54e54280aa559f2cf3ba03984f757e3f6be",
    "7badbb952cedc060cada2662421f57784d88ff5003155289ec38e78b6bae57c8": "620bfc4fdcc25da934adabe79c83819d6c22fa544a97a946ca4e239d486dced2",
    "fe7d0cfc185557bcc6f7c9451f5b3bc8edc16fd1b10b33a67feab7e17381bd39": "b92c8e9c43c8686a0801863900d5e82a4bce79e5661beba0f3513f793141bfc6",
    "c0646bfe4c7effe10d18f6da8b9915c369ecf77ab8e02622eb46c52a84589bbd": "c4a843c4a1bb86cf20fd51898d6418366031f9364e486f151b55af545d90ca68",
}


def annotate(item, asset):
    if (
        asset.get("collection") != "uiflow2-docs"
        or asset.get("role") != "api_reference"
        or asset.get("availability") != "available"
    ):
        return
    entries = _REVIEWED.get(asset.get("sha256"))
    if not entries:
        return
    warnings = [
        {"method": method, "line_start": first, "line_end": last, "reason": reason}
        for method, first, last, reason in entries
        if first <= item.get("line_end", last) and last >= item.get("line_start", first)
    ]
    if warnings:
        item.update(method_notices=warnings, review_required=True)


def pair(results, user):
    """Cross-reference already returned declarations without expanding the search."""
    flagged = [r["citation"] for r in results if r["citation"].get("method_notices")]
    if not flagged or "uiflow2-docs" not in user.allowed("text.read"):
        return
    for cite in flagged:
        expected = _PAIRS.get(cite["sha256"])
        if not expected or not cite.get("source_rev"):
            continue
        for notice in cite["method_notices"]:
            line = notice["line_start"]
            for result in results:
                sibling = result["citation"]
                if (
                    sibling["collection"] == "uiflow2-docs"
                    and sibling.get("sha256") == expected
                    and sibling.get("source_rev") == cite["source_rev"]
                    and sibling["line_start"] <= line <= sibling["line_end"]
                ):
                    notice["english"] = {
                        k: sibling[k] for k in ("asset_id", "doc_id", "revision", "sha256")
                    } | {"line_start": line, "line_end": line}
                    break
