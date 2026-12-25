"""The structured data of a record, as the syslog line carries it.

The syslog handler of ``MrMap.settings`` formats its records with the RFC 5424
formatter of ``system.logging.formatter``, which renders the structured data a
record carries as the SD-ID elements of the line. The values have to survive a
parser at the receiving end, so the escaping which RFC 5424 demands of them is
stated here once.
"""


def format_structured_data(structured_data: dict):
    extra_sd_elements = []
    for sdid, key_value_pairs in structured_data.items():
        sd = f"[{sdid}"
        for key, value in key_value_pairs.items():
            sd += f' {key}="{escape_sd_value(value)}"'
        sd += "]"
        extra_sd_elements.append(sd)

    return f"{''.join(extra_sd_elements)}"


def escape_sd_value(value: str) -> str:
    """
    Escaped einen SD-PARAM-Wert nach RFC5424.
    """
    if not isinstance(value, str):
        value = str(value)

    return (
        value.replace("\\", "\\\\")
             .replace("\"", "\\\"")
             .replace("]", "\\]")
             .replace("\n", "\\n")
             .replace("\r", "\\r")
    )
