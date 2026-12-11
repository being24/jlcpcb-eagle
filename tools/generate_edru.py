"""Generate JLCPCB design rules (.edru) and layer stackups (.estackup).

Run from the repository root:  uv run tools/generate_edru.py

Outputs, for 4/6/8 layers (1.6 mm):
  design rules/jlcpcb-<N>layers-standard.edru   values reachable without paid options
  design rules/jlcpcb-<N>layers-extended.edru   values that JLCPCB says cost extra or are limited
  estackup/<N>-layer.estackup

Sources: https://jlcpcb.com/capabilities/pcb-capabilities and the standard stackups
(JLC04161H-7628 / JLC06161H-3313 / JLC08161H-2116) read from
https://jlcpcb.com/pcb-impedance-calculator.
"""

import uuid
from dataclasses import dataclass
from pathlib import Path
from xml.dom import minidom
from xml.sax.saxutils import escape

OUTER_CU = 0.035  # mm, 1 oz
INNER_CU = 0.0152  # mm, 1/2 oz as finished at JLCPCB (4-8 layers)
CORE_ER = 4.5  # existing value; JLCPCB does not publish core permittivity
PREPREG_ER = {"7628": 4.4, "3313": 4.1, "2116": 4.16, "1080": CORE_ER}  # 1080 is not published


@dataclass(frozen=True)
class Dielectric:
    kind: str  # "Core" or "Prepreg"
    thickness: float  # mm
    er: float


@dataclass(frozen=True)
class Stackup:
    code: str
    layers: int
    # Dielectrics from top to bottom; len == layers - 1.
    dielectrics: tuple[Dielectric, ...]
    # EAGLE layer numbers of the signal layers from top to bottom (extended numbering).
    numbers: tuple[int, ...]
    layer_setup: str
    inner_names: tuple[str, ...]


def prepreg(kind: str, mm: float) -> Dielectric:
    return Dielectric("Prepreg", mm, PREPREG_ER[kind])


def core(mm: float) -> Dielectric:
    return Dielectric("Core", mm, CORE_ER)


STACKUPS = (
    Stackup(
        "JLC04161H-7628", 4,
        (prepreg("7628", 0.2104), core(1.065), prepreg("7628", 0.2104)),
        (1, 2, 63, 64), "(1+2*63+64)",
        ("Route2_GND", "Route63_PWR"),
    ),
    Stackup(
        "JLC06161H-3313", 6,
        (prepreg("3313", 0.0994), core(0.55), prepreg("2116", 0.1088), core(0.55), prepreg("3313", 0.0994)),
        (1, 2, 3, 62, 63, 64), "(1+2*3+62*63+64)",
        ("Route2", "Route3", "Route62", "Route63"),
    ),
    Stackup(
        "JLC08161H-2116", 8,
        # The calculator lists two 0.0764 mm 1080 sheets between the inner cores; merged here.
        (prepreg("2116", 0.1164), core(0.3), prepreg("1080", 0.1528), core(0.3),
         prepreg("1080", 0.1528), core(0.3), prepreg("2116", 0.1164)),
        (1, 2, 3, 4, 61, 62, 63, 64), "(1+2*3+4*61+62*63+64)",
        ("Route2", "Route3", "Route4", "Route61", "Route62", "Route63"),
    ),
)


@dataclass(frozen=True)
class Variant:
    name: str
    title: str
    min_width: str
    min_drill: str
    via_ring: str  # minimum via restring
    wire_pad: str
    notes: str  # extra <li> lines for the description


STANDARD = Variant(
    "standard", "Standard (no paid options)",
    min_width="0.09mm", min_drill="0.2mm", via_ring="0.125mm", wire_pad="0.1mm",
    notes=(
        "Via: hole 0.2mm / diameter 0.45mm or larger, or hole 0.3mm or larger. "
        "JLCPCB charges extra for 0.1/0.15mm holes and for 0.2/0.25mm holes with diameter under 0.45mm."
    ),
)
EXTENDED = Variant(
    "extended", "Extended (paid options / limits)",
    min_width="3mil", min_drill="0.15mm", via_ring="0.05mm", wire_pad="0.09mm",
    notes=(
        "Via: hole 0.15mm / diameter 0.25mm (costs extra). Trace 3mil only in BGA fan-out, "
        "pad-to-trace 0.09mm only for BGA pads. Fill and cap vias for via-in-pad "
        "(default from 6 layers, optional for 4 layers)."
    ),
)
VARIANTS = (STANDARD, EXTENDED)


def mm(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".") + "mm"


def layer_id(number: int) -> int:
    # Extended layer numbers above 16 are stored with an offset of 240 (63 -> 303, 64 -> 304).
    return number + 240 if number > 16 else number


def legacy_index(number: int) -> int:
    # The 16-slot mtCopper/mtIsolate lists use classic numbering (63 -> 15, 64 -> 16).
    return number - 48 if number > 16 else number


def signal_names(s: Stackup) -> list[str]:
    return ["Top", *s.inner_names, "Bottom"]


def copper_mm(index: int, s: Stackup) -> float:
    return OUTER_CU if index in (0, s.layers - 1) else INNER_CU


def layerdefs(s: Stackup) -> list[str]:
    names = signal_names(s)
    cores = [d for d in s.dielectrics if d.kind == "Core"]
    out: list[str] = []
    core_no = 0
    prepreg_no = len(cores)
    for i in range(s.layers):
        out.append(signal_def(s, i, names[i]))
        if i < s.layers - 1:
            d = s.dielectrics[i]
            if d.kind == "Core":
                core_no += 1
                no = core_no
            else:
                prepreg_no += 1
                no = prepreg_no
            out.append(dielectric_def(s, d, no))
    return out


def stable_id(s: Stackup, key: str) -> str:
    return "{" + str(uuid.uuid5(uuid.NAMESPACE_URL, f"jlcpcb-eagle/{s.code}/{key}")) + "}"


def signal_def(s: Stackup, i: int, name: str) -> str:
    outer = i in (0, s.layers - 1)
    weight = "1oz" if outer else "1/2oz"
    return (
        f' <layerdef type="Signal" id="{stable_id(s, name)}" layer="{layer_id(s.numbers[i])}" name="{name}" locally_modified_material="yes">\n'
        f' <material name="User Defined" thickness="{mm(copper_mm(i, s))}" weight="{weight}" process="Electro Deposited" source="User"/>\n'
        "</layerdef>"
    )


def dielectric_def(s: Stackup, d: Dielectric, no: int) -> str:
    extra = 'construction=""' if d.kind == "Core" else 'glass_style=""'
    return (
        f' <layerdef type="{d.kind}" id="{stable_id(s, f"dielectric-{no}-{d.kind}")}" layer="{no}" name="Dielectric-{no}" locally_modified_material="yes">\n'
        f' <material name="User Defined" {extra} thickness="{mm(d.thickness)}" resin="50%" dielectric_constant_1g="{d.er}" dissipation_factor_1g="0.02" glass_transition_temperature="125degC" source="User"/>\n'
        "</layerdef>"
    )


def stackup_body(s: Stackup) -> str:
    via = f' <viadef name="Thru 1:64" startlayer="1" stoplayer="{layer_id(s.numbers[-1])}" complement="no"/>'
    return "\n".join([*layerdefs(s), via])


def mt_params(s: Stackup) -> tuple[str, str]:
    copper = [OUTER_CU] * 16
    isolate = [0.15] * 15  # unused slots keep a filler value
    idx = [legacy_index(n) for n in s.numbers]
    for i, slot in enumerate(idx):
        copper[slot - 1] = copper_mm(i, s)
        if i < s.layers - 1:
            isolate[slot - 1] = s.dielectrics[i].thickness
    return " ".join(mm(v) for v in copper), " ".join(mm(v) for v in isolate)


def description(s: Stackup, v: Variant) -> str:
    items = [
        "Board thickness: 1.6mm, stackup " + s.code,
        "Copper weight: outer layers 1oz, inner layers 1/2oz",
        v.notes,
        "Copper to board edge: 0.2mm (routed), V-cut needs 0.4mm (not checked)",
        "Via hole to hole: 0.2mm, pad hole to hole: 0.45mm (not checked, one drill distance rule only)",
        "Soldermask bridge: 0.1mm (0.13mm for black/white), not checked",
    ]
    li = "".join(f"<li>{escape(t)}</li>" for t in items)
    return escape(f"<b>JLCPCB design rules ({s.layers} layers) - {v.title}</b><ul>{li}</ul>")


def rules_xml(v: Variant) -> str:
    # builtin_ruleid values and priorities follow the existing file; only values differ per variant.
    return f"""<rules>
<rulecategory type="Copper Clearance" manualdrc="yes" livedrc="yes"/>
 <rulecategory type="Keepout Clearance" manualdrc="yes" livedrc="yes"/>
 <rulecategory type="Solder-Mask Clearance" manualdrc="yes" livedrc="yes"/>
 <rulecategory type="Dimension Clearance" manualdrc="yes" livedrc="yes"/>
 <rulecategory type="Drill Distance" manualdrc="yes" livedrc="yes"/>
 <rulecategory type="Restrict Clearance" manualdrc="yes" livedrc="yes"/>
 <rulecategory type="Minimum Drill Size" manualdrc="yes" livedrc="yes"/>
 <rulecategory type="Minimum Copper Width" manualdrc="yes" livedrc="yes"/>
 <rulecategory type="Acute Angle" manualdrc="yes" livedrc="yes"/>
 <rulecategory type="Air-Wire" manualdrc="yes" livedrc="yes"/>
 <rulecategory type="Small Gap" manualdrc="yes" livedrc="yes"/>
 <rulecategory type="Wire Stub" manualdrc="yes" livedrc="no"/>
 <rulecategory type="Matched Lengths" manualdrc="yes" livedrc="yes"/>
 <rulecategory type="Via Restrict Clearance" manualdrc="yes" livedrc="yes"/>
 <rulecategory type="Teardrop" manualdrc="no" livedrc="no"/>
 <rule type="Minimum Copper Width" builtin_ruleid="14" enabled="yes" priority="0" value="{v.min_width}" preferredvalue="0.09mm" check_polywidth="no" name="minimum-copper-width-1"/>
 <rule type="Minimum Drill Size" builtin_ruleid="15" enabled="yes" priority="0" value="{v.min_drill}" preferredvalue="{v.min_drill}" name="minimum-drill-size-1"/>
 <rule type="Teardrop" builtin_ruleid="22" enabled="yes" priority="0" onescope="is_via" lengthratio="0.5" widthratio="0.7" curved_sides="no" auto_generate="no" name="teardrop-1"/>
 <rule type="Teardrop" builtin_ruleid="23" enabled="yes" priority="1" onescope="is_pad" lengthratio="0.5" widthratio="0.7" curved_sides="no" auto_generate="no" name="teardrop-2"/>
 <rule type="Teardrop" builtin_ruleid="24" enabled="yes" priority="2" onescope="is_smd" lengthratio="0.5" widthratio="0.7" curved_sides="no" auto_generate="no" name="teardrop-3"/>
 <rule type="Teardrop" builtin_ruleid="25" enabled="yes" priority="3" onescope="is_wire_polygon" lengthratio="0.5" widthratio="0.9" curved_sides="no" auto_generate="no" name="teardrop-4"/>
 <rule type="Acute Angle" builtin_ruleid="16" enabled="yes" priority="0" name="acute-angle-1"/>
 <rule type="Wire Stub" builtin_ruleid="17" enabled="yes" priority="0" name="wire-stub-1"/>
 <rule type="Air-Wire" builtin_ruleid="19" enabled="yes" priority="0" name="air-wire-1"/>
 <rule type="Matched Lengths" builtin_ruleid="20" enabled="yes" priority="0" tolerance="40mil" gapfactor="2.5" name="matched-lengths-1"/>
 <rule type="Copper Clearance" builtin_ruleid="5" enabled="yes" priority="0" onescope="is_via" otherscope="is_via" value="0.1mm" preferredvalue="0.1mm" samesignal="no" name="copper-clearance-6"/>
 <rule type="Copper Clearance" builtin_ruleid="2" enabled="yes" priority="1" onescope="is_wire_polygon" otherscope="is_via" value="10mil" preferredvalue="10mil" samesignal="no" name="copper-clearance-3"/>
 <rule type="Copper Clearance" builtin_ruleid="1" enabled="yes" priority="2" onescope="is_wire_polygon" otherscope="is_pad_smd" value="{v.wire_pad}" preferredvalue="{v.wire_pad}" samesignal="no" name="copper-clearance-2"/>
 <rule type="Copper Clearance" builtin_ruleid="0" enabled="yes" priority="3" onescope="is_wire_polygon" otherscope="is_wire_polygon" value="0.09mm" preferredvalue="0.09mm" samesignal="no" name="copper-clearance-1"/>
 <rule type="Copper Clearance" builtin_ruleid="3" enabled="yes" priority="4" onescope="is_pad_smd" otherscope="is_pad_smd" value="0.15mm" preferredvalue="0.15mm" samesignal="no" name="copper-clearance-4"/>
 <rule type="Copper Clearance" builtin_ruleid="4" enabled="yes" priority="5" onescope="is_pad_smd" otherscope="is_via" value="0.1mm" preferredvalue="0.1mm" samesignal="no" name="copper-clearance-5"/>
 <rule type="Copper Clearance" builtin_ruleid="6" enabled="yes" priority="6" onescope="is_smd" otherscope="is_pad" value="0mil" preferredvalue="0mil" samesignal="yes" name="copper-clearance-7"/>
 <rule type="Copper Clearance" builtin_ruleid="7" enabled="yes" priority="7" onescope="is_smd" otherscope="is_via" value="0mil" preferredvalue="5mil" samesignal="yes" name="copper-clearance-8"/>
 <rule type="Copper Clearance" builtin_ruleid="8" enabled="yes" priority="8" onescope="is_smd" otherscope="is_smd" value="0mil" preferredvalue="0mil" samesignal="yes" name="copper-clearance-9"/>
 <rule type="Dimension Clearance" builtin_ruleid="9" enabled="yes" priority="0" value="0.2mm" preferredvalue="0.2mm" name="dimension-clearance-1"/>
 <rule type="Restrict Clearance" builtin_ruleid="10" enabled="yes" priority="0" value="0mil" preferredvalue="0mil" name="restrict-clearance-1"/>
 <rule type="Via Restrict Clearance" builtin_ruleid="21" enabled="yes" priority="0" value="0mil" preferredvalue="0mil" name="via-restrict-clearance-1"/>
 <rule type="Solder-Mask Clearance" builtin_ruleid="11" enabled="no" priority="0" value="0mil" preferredvalue="0.15mm" check_name="yes" check_value="no" name="solder-mask-clearance-1"/>
 <rule type="Small Gap" builtin_ruleid="18" enabled="yes" priority="0" name="small-gap-1"/>
 <rule type="Drill Distance" builtin_ruleid="12" enabled="yes" priority="0" value="0.2mm" preferredvalue="0.2mm" name="drill-distance-1"/>
 <rule type="Keepout Clearance" builtin_ruleid="13" enabled="yes" priority="0" value="0mil" preferredvalue="0mil" name="keepout-clearance-1"/>
 </rules>"""


def params_xml(s: Stackup, v: Variant) -> str:
    copper, isolate = mt_params(s)
    return f"""<param name="mdWireWire" value="0.09mm"/>
<param name="mdWirePad" value="{v.wire_pad}"/>
<param name="mdWireVia" value="10mil"/>
<param name="mdPadPad" value="0.15mm"/>
<param name="mdPadVia" value="0.1mm"/>
<param name="mdViaVia" value="0.1mm"/>
<param name="mdSmdPad" value="0mil"/>
<param name="mdSmdVia" value="0mil"/>
<param name="mdSmdSmd" value="0mil"/>
<param name="mdCopperDimension" value="0.2mm"/>
<param name="mdDrill" value="0.2mm"/>
<param name="msWidth" value="{v.min_width}"/>
<param name="msDrill" value="{v.min_drill}"/>
<param name="dpMaxLengthDifference" value="40mil"/>
<param name="dpGapFactor" value="2.5"/>
<description language="en">{description(s, v)}</description>
<param name="layerSetup" value="{s.layer_setup}"/>
<param name="mtCopper" value="{copper}"/>
<param name="mtIsolate" value="{isolate}"/>
<param name="mdViaViaSameLayer" value="6mil"/>
<param name="mnLayersViaInSmd" value="2"/>
<param name="mdSmdStop" value="0mil"/>
<param name="msMicroVia" value="0.1mm"/>
<param name="msBlindViaRatio" value="0.9"/>
<param name="rvPadTop" value="0.4"/>
<param name="rvPadInner" value="0"/>
<param name="rvPadBottom" value="0.4"/>
<param name="rvViaOuter" value="0"/>
<param name="rvViaInner" value="0"/>
<param name="rvMicroViaOuter" value="0"/>
<param name="rvMicroViaInner" value="0"/>
<param name="rlMinPadTop" value="10mil"/>
<param name="rlMaxPadTop" value="80mil"/>
<param name="rlMinPadInner" value="10mil"/>
<param name="rlMaxPadInner" value="20mil"/>
<param name="rlMinPadBottom" value="10mil"/>
<param name="rlMaxPadBottom" value="80mil"/>
<param name="rlMinViaOuter" value="{v.via_ring}"/>
<param name="rlMaxViaOuter" value="20mil"/>
<param name="rlMinViaInner" value="{v.via_ring}"/>
<param name="rlMaxViaInner" value="20mil"/>
<param name="rlMinMicroViaOuter" value="3mil"/>
<param name="rlMaxMicroViaOuter" value="20mil"/>
<param name="rlMinMicroViaInner" value="4mil"/>
<param name="rlMaxMicroViaInner" value="20mil"/>
<param name="psTop" value="-1"/>
<param name="psBottom" value="-1"/>
<param name="psFirst" value="-1"/>
<param name="psElongationLong" value="100"/>
<param name="psElongationOffset" value="100"/>
<param name="mvStopFrame" value="1"/>
<param name="mvCreamFrame" value="0"/>
<param name="mlMinStopFrame" value="0.05mm"/>
<param name="mlMaxStopFrame" value="0.05mm"/>
<param name="mlMinCreamFrame" value="0mil"/>
<param name="mlMaxCreamFrame" value="0mil"/>
<param name="mlViaStopLimit" value="16mil"/>
<param name="srRoundness" value="0"/>
<param name="srMinRoundness" value="0mil"/>
<param name="srMaxRoundness" value="0mil"/>
<param name="slThermalIsolate" value="10mil"/>
<param name="slThermalsForVias" value="0"/>
<param name="checkAngle" value="0"/>
<param name="checkRestrict" value="1"/>
<param name="checkStop" value="0"/>
<param name="checkValues" value="0"/>
<param name="checkNames" value="1"/>
<param name="checkWireStubs" value="1"/>
<param name="checkPolygonWidth" value="0"/>
<param name="useDiameter" value="13"/>
<param name="removeAnnularRing" value="0"/>
<param name="maxErrors" value="50"/>"""


def edru(s: Stackup, v: Variant) -> str:
    return f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE designrules SYSTEM "eagle.dtd">
<eagle version="9.7.0">
<designrules name="jlcpcb-{s.layers}layers-{v.name}.edru" version="V2_ExtendedLayers">
<classes>
<class number="0" name="default">
</class>
<class number="1" name="PWR">
</class>
</classes>
{rules_xml(v)}
{params_xml(s, v)}
<layerstackup name="Default Layer Stack" type="Standard Stackup" version="V2" display_unit="mic" roughness_model="0">
{stackup_body(s)}
 </layerstackup>
 </designrules>
</eagle>
"""


def estackup(s: Stackup) -> str:
    return f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE eagle SYSTEM "eagle.dtd">
<eagle version="9.7.0">
<layerstackup name="{s.code}" type="Standard Stackup" version="V2" symetrical="yes" display_unit="mic" roughness_model="0" surface_roughness="0.001mm" surface_huray_noduleradius="0.0005mm" surface_huray_surfaceratio="1" allow_instack_material_edit="yes" core_color="#FF626262" prepreg_color="#FFB1B1B1" dielectric_color="#FF9E9E9E">
{stackup_body(s)}
 </layerstackup>
 </eagle>
"""


def total_thickness(s: Stackup) -> float:
    copper = sum(copper_mm(i, s) for i in range(s.layers))
    return copper + sum(d.thickness for d in s.dielectrics)


def check(s: Stackup, texts: list[str]) -> None:
    assert len(s.dielectrics) == s.layers - 1
    assert len(s.numbers) == s.layers == len(signal_names(s))
    assert abs(total_thickness(s) - 1.6) < 0.16, (s.code, total_thickness(s))  # JLCPCB: 1.6 mm +/-10%
    for text in texts:
        minidom.parseString(text.split("\n", 1)[1].replace("<!DOCTYPE designrules SYSTEM \"eagle.dtd\">", "").replace("<!DOCTYPE eagle SYSTEM \"eagle.dtd\">", ""))


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    for s in STACKUPS:
        texts = [edru(s, v) for v in VARIANTS] + [estackup(s)]
        check(s, texts)
        for v, text in zip(VARIANTS, texts):
            (root / "design rules" / f"jlcpcb-{s.layers}layers-{v.name}.edru").write_text(text, encoding="utf-8", newline="\r\n")
        (root / "estackup" / f"{s.layers}-layer.estackup").write_text(texts[-1], encoding="utf-8", newline="\r\n")
        print(f"{s.code}: total {total_thickness(s):.4f} mm")


if __name__ == "__main__":
    main()
