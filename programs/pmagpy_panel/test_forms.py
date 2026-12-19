"""Tests for the forms the conversion registry's Fields generate.

    pytest programs/pmagpy_panel/test_forms.py -q
"""
import pytest

pn = pytest.importorskip("panel")

from pmagpy_app_magic_tools.convert_registry import FORMATS, Field, build_kwargs  # noqa: E402
from pmagpy_panel.forms import Form  # noqa: E402


class TestWidgets:
    def test_each_kind_gets_its_widget_and_reads_back(self):
        fields = (
            Field("location", "text", "Location", default="unknown"),
            Field("specnum", "int", "Specimen characters", default=1),
            Field("volume", "float", "Volume", default=12),
            Field("lat", "float", "Latitude"),                                   # no default: left blank
            Field("noave", "bool", "Keep replicates", default=False),
            Field("experiment", "choice", "Experiment", choices=(("Demag", "demagnetization"), ("PI", "paleointensity")),
                  default="PI", required=True),
            Field("codelist", "codes", "Protocols", choices=(("AF", "AF"), ("T", "thermal")), required=True),
            Field("samp_con", "naming", "Naming", default="1"),
        )
        form = Form(fields)
        w = form.widgets
        assert isinstance(w["location"], pn.widgets.TextInput) and w["location"].value == "unknown"
        assert isinstance(w["specnum"], pn.widgets.IntInput) and w["specnum"].value == 1
        assert isinstance(w["volume"], pn.widgets.FloatInput) and w["volume"].value == 12
        assert isinstance(w["lat"], pn.widgets.TextInput) and w["lat"].value == ""
        assert isinstance(w["noave"], pn.widgets.Checkbox)
        assert isinstance(w["experiment"], pn.widgets.Select) and w["experiment"].value == "PI"
        assert list(w["experiment"].options) == ["demagnetization", "paleointensity"]     # labels shown, values kept
        assert isinstance(w["codelist"], pn.widgets.MultiChoice) and w["codelist"].value == []
        assert w["experiment"].name == "Experiment *"                                        # required is marked
        values = form.values()
        assert values["lat"] == "" and values["samp_con"] == "1" and values["experiment"] == "PI"
        assert form.missing() == ["Protocols"]
        w["codelist"].value = ["AF", "T"]
        assert form.missing() == [] and form.values()["codelist"] == ["AF", "T"]

    def test_a_required_choice_without_a_default_starts_blank(self):
        form = Form(FORMATS["generic"].fields)
        experiment = form.widgets["experiment"]
        assert experiment.value == "" and list(experiment.options)[0] == "—"
        assert "Experiment" in form.missing()
        experiment.value = "Demag"
        assert "Experiment" not in form.missing()

    def test_naming_convention_asks_for_z_only_when_it_matters(self):
        form = Form((Field("samp_con", "naming", "Naming", default="4-2"),))
        select, z = form.widgets["samp_con"], form.extras["samp_con"]
        assert select.value == "4" and z.value == 2 and z.visible is True
        assert form.values()["samp_con"] == "4-2"
        select.value = "3"
        assert z.visible is False and form.values()["samp_con"] == "3"
        select.value = "7"
        z.value = 3
        assert z.visible is True and form.values()["samp_con"] == "7-3"

    def test_switching_fields_keeps_values_that_carry_over(self):
        form = Form(FORMATS["sio"].fields)
        form.widgets["location"].value = "Hawaii"
        form.widgets["specnum"].value = 2
        form.set_fields(FORMATS["cit"].fields)
        assert form.widgets["location"].value == "Hawaii" and form.widgets["specnum"].value == 2
        assert "sitename" in form.widgets and "codelist" not in form.widgets
        assert len(form.box) == len(FORMATS["cit"].fields)

    def test_the_fields_not_named_first_are_folded_away(self):
        form = Form()
        form.set_fields(FORMATS["sio"].fields, first=("location", "samp_con"))
        # the lab protocols are required, so they are never folded away
        assert len([o for o in form.box if o.visible]) == 3 and form.box[0].name == "Lab protocols *"
        assert form.rest_card.visible and form.rest_card.collapsed
        assert set(form.values()) == {f.name for f in FORMATS["sio"].fields}                # folded, not left out
        form.widgets["labfield"].value = 40
        form.set_fields(FORMATS["sio"].fields, first=("location", "samp_con"))
        assert form.widgets["labfield"] in list(form.box)                     # what was set by hand stays in sight

    def test_an_untouched_default_does_not_follow_into_a_format_that_defaults_the_other_way(self):
        form = Form(FORMATS["bgc"].fields)                       # BGC timestamps are Berkeley's
        assert form.values()["timezone"] == "US/Pacific"
        form.set_fields(FORMATS["jr6_txt"].fields)               # REMA6's own default must show
        assert form.values()["timezone"] == "UTC"
        form.widgets["timezone"].value = "Europe/Rome"           # but a choice the analyst made does carry
        form.set_fields(FORMATS["bgc"].fields)
        form.set_fields(FORMATS["jr6_txt"].fields)
        assert form.values()["timezone"] == "Europe/Rome"

    def test_the_replicate_choice_names_both_ways(self):
        form = Form(FORMATS["cit"].fields)
        w = form.widgets["noave"]
        assert isinstance(w, pn.widgets.Select) and w.name == "Replicate measurements"
        assert list(w.options) == ["Keep replicate measurements", "Average replicate measurements"]
        assert w.value is True
        w.value = False
        assert form.values()["noave"] is False

    def test_every_registered_format_builds_a_form_the_registry_accepts(self, tmp_path):
        for key, fmt in FORMATS.items():
            form = Form(fmt.fields)
            values = form.values()
            kwargs = build_kwargs(fmt, values, str(tmp_path / "in.dat"), str(tmp_path))
            assert fmt.output_dir_kw in kwargs, key


class TestFieldsThatApply:
    def test_a_field_shows_only_while_the_choice_it_depends_on_is_made(self):
        form = Form(FORMATS["orient"].fields)
        value = form.slots["azimuth_declination_value"]
        assert value.visible is False and "Azimuth declination (°)" not in form.missing()
        form.widgets["azimuth_declination"].value = "value"
        assert value.visible is True and form.missing() == ["Azimuth declination (°)"]

    def test_protocols_bring_their_own_questions(self):
        form = Form(FORMATS["sio"].fields)
        shown = lambda: {n for n in ("labfield", "phi", "peakfield", "coil", "cooling_rates") if form.slots[n].visible}
        assert shown() == set()
        form.widgets["codelist"].value = ["T"]
        assert shown() == {"labfield", "phi"}
        form.widgets["codelist"].value = ["AF", "ANI"]
        assert shown() == {"labfield", "peakfield"}
        form.widgets["codelist"].value = ["T", "CR"]
        assert shown() == {"labfield", "phi", "cooling_rates"} and form.missing() == ["Cooling rates"]


class TestOrientationCodes:
    def test_orientation_codes_are_chosen_not_typed(self):
        """CIT's orientation methods are a pick-list of MagIC's SO- codes, joined with ':' for the converter."""
        cit = FORMATS["cit"]
        field = next(f for f in cit.fields if f.name == "methods")
        form = Form(cit.fields)
        w = form.widgets["methods"]
        assert isinstance(w, pn.widgets.MultiChoice) and w.value == []      # none by default: the converter adds SO-CMD-NORTH
        assert all(v.startswith("SO-") for v in w.options.values()) and "SO-SUN" in w.options.values()
        w.value = ["SO-SUN", "SO-CMD-NORTH"]
        assert build_kwargs(cit, form.values(), "x.sam", ".", ".")["methods"] == "SO-SUN:SO-CMD-NORTH"
        # a code remembered from an earlier conversion stays chosen even if the list lacks it
        again = Form((field,), {"methods": "SO-MAG:SO-XYZ"})
        assert again.widgets["methods"].value == ["SO-MAG", "SO-XYZ"]

    def test_sampling_codes_are_chosen_not_typed(self):
        for key in ("orient", "azdip", "2g_bin"):
            w = Form(FORMATS[key].fields).widgets["gmeths"]
            assert isinstance(w, pn.widgets.MultiChoice) and w.value and all(v[:3] in ("FS-", "SO-") for v in w.value)


class TestVocabularies:
    def test_a_field_offers_the_vocabulary_of_its_column(self):
        fields = (Field("lithologies", "codes", "Lithologies", vocabulary="sites.lithologies"),
                  Field("location_type", "choice", "Type", default="", choices=(("", "from the data"),),
                        vocabulary="locations.location_type"))
        form = Form(fields)
        lithologies = form.widgets["lithologies"]
        assert "Basalt" in lithologies.options.values() and len(lithologies.options) > 900
        types = list(form.widgets["location_type"].options.values())
        assert types[0] == "" and "Outcrop" in types and form.values()["location_type"] == ""
        form.widgets["lithologies"].value = ["Basalt", "Andesite"]
        assert form.values()["lithologies"] == ["Basalt", "Andesite"]

    def test_a_naming_field_may_offer_its_own_choice_first(self):
        form = Form((Field("samp_con", "naming", "Sites from", default="",
                           choices=(("", "each file is a site"),)),))
        assert list(form.widgets["samp_con"].options)[0] == "each file is a site"
        assert form.values()["samp_con"] == ""
        form.widgets["samp_con"].value = "4"
        form.extras["samp_con"].value = 2
        assert form.values()["samp_con"] == "4-2"
