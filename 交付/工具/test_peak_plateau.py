# -*- coding: utf-8 -*-
"""Regression for the shallow false valley on the Example.csv tooth crest."""
import csv
import json
import os
import runpy
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.argv = ["baseline"]
_BASE = runpy.run_path(
    os.path.join(ROOT, "交付", "工具", "run_baseline.py"),
    run_name="_peak_plateau_regression")
_MAIN = _BASE["load_main_module"]()
CSV = r"D:\lW_JianCe\data_luowen\1214\Example.csv"
CURRENT_CSV = r"D:\lW_JianCe\data_luowen\Example.csv"


def read_current_csv(path):
    """Parse this export format into the same mm units as main.data_get."""
    xs, ys = [], []
    with open(path, "r", encoding="utf-8", errors="replace", newline="") as f:
        for row in csv.reader(f):
            if len(row) < 2 or not row[1]:
                continue
            fields = row[1].split(",", 1)[0].strip().strip('"').split(";")
            if len(fields) < 2:
                continue
            try:
                x_raw, y_raw = float(fields[0]), float(fields[1])
            except ValueError:
                continue
            if y_raw <= -999998:
                continue
            if not xs:
                x0 = x_raw
            xs.append(abs(x_raw - x0) / 100.0)
            ys.append(y_raw / 10000.0)
    return xs, ys


class PeakPlateauRegression(unittest.TestCase):
    def _example51_data(self):
        path = os.environ.get("LW_EXAMPLE51_CSV")
        if not path or not os.path.isfile(path):
            self.skipTest("Set LW_EXAMPLE51_CSV to a local Example (51).csv file")
        return read_current_csv(path)
    def test_periodic_detector_rejects_invalid_coordinates_and_pitch(self):
        x, y = read_current_csv(CURRENT_CSV)
        detect = _MAIN["_periodic_thread_extrema"]
        for pitch in (0, -1, float("nan"), float("inf")):
            with self.subTest(pitch=pitch):
                self.assertIsNone(detect(x, y, pitch))
        for value in (float("nan"), float("inf")):
            bad_y = list(y)
            bad_y[520] = value
            self.assertIsNone(detect(x, bad_y, 0.7))
        backwards_x = list(x)
        backwards_x[520] = backwards_x[519] - 0.1
        self.assertIsNone(detect(backwards_x, y, 0.7))

    def test_periodic_detector_does_not_capture_ordinary_thread(self):
        x = [i / 50.0 for i in range(1000)]
        import math
        y = [math.cos(2 * math.pi * v) for v in x]
        self.assertIsNone(_MAIN["_periodic_thread_extrema"](x, y, 0.7))

    def test_physical_spacing_and_production_parser(self):
        import luowen_config
        import luowen_datasource
        fr = luowen_datasource.DataSource(luowen_config.Config(None)).fetch(CURRENT_CSV)
        self.assertTrue(fr.ok, fr.error)
        x, y = read_current_csv(CURRENT_CSV)
        self.assertEqual(fr.x, x)
        self.assertEqual(fr.y, y)
        detect = _MAIN["_periodic_thread_extrema"]
        # Repeated encoder coordinates are valid; both pitch settings recover all teeth.
        for pitch in (0.7, 1.6):
            peaks, troughs = detect(fr.x, fr.y, pitch)
            self.assertEqual(list(peaks), [512, 535, 569, 599, 628, 656, 683, 707, 730])
            self.assertEqual(list(troughs), [523, 554, 581, 608, 638, 666, 693, 718, 743])

    def test_example7_long_transition_does_not_mark_ramp_as_teeth(self):
        sample = r"D:\\lW_JianCe\\data_luowen\\11.3\\Example (7).csv"
        self.assertTrue(os.path.isfile(sample), "second screenshot CSV missing")
        x, y = read_current_csv(sample)
        trim = _MAIN["leadInTrimIndex"](y)
        peaks, troughs = _MAIN["data_findPeakTrough"](x[trim:], y[trim:], 0.7)
        peak_x = [round(x[int(i) + trim], 2) for i in peaks]
        trough_x = [round(x[int(i) + trim], 2) for i in troughs]
        self.assertEqual(len(peaks), 15)
        self.assertEqual(len(troughs), 14)
        self.assertEqual(peak_x, [9.12, 11.27, 12.90, 14.93, 17.30, 18.98, 21.11,
                                 22.95, 25.10, 26.90, 29.11, 31.35, 32.98, 34.90, 36.88])
        self.assertEqual(trough_x, [10.07, 12.10, 14.07, 16.07, 18.05, 20.08, 22.05,
                                   24.07, 26.08, 28.03, 30.08, 32.07, 34.07, 36.10])
        run_one = _BASE["run_one"]
        globals_ = run_one.__globals__
        old_loader, old_jianju = globals_["make_loader"], globals_["BASE"]["jianju"]
        globals_["make_loader"] = lambda _g, path: lambda: read_current_csv(path)
        globals_["BASE"]["jianju"] = 0.7
        try:
            rec = run_one(_MAIN, sample, None, 1, 0.19)
        finally:
            globals_["make_loader"] = old_loader
            globals_["BASE"]["jianju"] = old_jianju
        self.assertTrue(rec["ok"], rec.get("error"))
        self.assertEqual(rec["peak_count"], 15)
        self.assertEqual(rec["trough_count"], 14)

    def test_periodic_detector_is_independent_of_coordinate_origin(self):
        detect = _MAIN["_periodic_thread_extrema"]
        for path in (CURRENT_CSV, r"D:/lW_JianCe/data_luowen/11.3/Example (7).csv"):
            x, y = read_current_csv(path)
            trim = _MAIN["leadInTrimIndex"](y)
            x, y = x[trim:], y[trim:]
            expected = detect(x, y, 0.7)
            self.assertIsNotNone(expected)
            for shift in (-100.0, 100.0):
                actual = detect([v + shift for v in x], y, 0.7)
                self.assertIsNotNone(actual)
                self.assertEqual(list(actual[0]), list(expected[0]))
                self.assertEqual(list(actual[1]), list(expected[1]))

    def test_golden_xy_samples_keep_peak_lists_and_hard_outputs(self):
        golden_dir = os.path.join(ROOT, "交付", "回归基线_golden_20261213")
        samples = (
            (r"D:\\lW_JianCe\\DZICS_CSVDATA\\XY_Data_2026_10_29_11_28_13.csv",
             "XY_Data_2026_10_29_11_28_13__main_r0.19_L1.json"),
            (r"D:\\lW_JianCe\\DZICS_CSVDATA\\XY_Data_2026_10_30_00_53_27.csv",
             "XY_Data_2026_10_30_00_53_27__main_r0.19_L1.json"),
        )
        g = _BASE["load_main_module"]()
        for csv_path, golden_name in samples:
            self.assertTrue(os.path.isfile(csv_path), "golden CSV missing: " + csv_path)
            with open(os.path.join(golden_dir, golden_name), encoding="utf-8") as f:
                expected = json.load(f)
            actual = _BASE["run_one"](g, csv_path, None, 1, 0.19)
            self.assertTrue(actual["ok"], actual.get("error"))
            for field in ("peak_idx", "trough_idx", "plc_payload", "sanwei_payload",
                          "sendLuoDiGao", "sendLuoZhongGao", "sendLuoDingGao",
                          "sendLuoGaoCha", "sendLuoJianju", "sendLuoJiaJiao1",
                          "sendLuoJiaJiao2", "sendLuoJiaJiao3", "OKNG_All", "OKNG_Each"):
                self.assertEqual(actual.get(field), expected.get(field),
                                 "%s changed for %s" % (field, os.path.basename(csv_path)))

    def test_current_example_uses_only_periodic_thread_region(self):
        self.assertTrue(os.path.isfile(CURRENT_CSV), "current Example.csv missing")
        x, y = read_current_csv(CURRENT_CSV)
        self.assertEqual(len(y), 750)
        peaks, troughs = _MAIN["data_findPeakTrough"](x, y, 0.7)
        peak_x = [x[int(i)] for i in peaks]
        trough_x = [x[int(i)] for i in troughs]
        # The 0..13 mm platform/entry slope is not threaded geometry.
        self.assertEqual(len(peaks), 9)
        self.assertEqual(len(troughs), 9)
        self.assertGreaterEqual(min(peak_x), 13.7)
        self.assertGreaterEqual(min(trough_x), 14.1)
        self.assertLess(max(peak_x), 22.0)

    def test_current_example_analysis_keeps_detected_teeth(self):
        x, y = read_current_csv(CURRENT_CSV)
        lw = _MAIN["luowenClass"]([0.7, 2, 2, 0.19, 1, 100.0])
        lw.original_data = [x, y]
        lw.findPeakTrough()
        lw.cutData()
        original_peaks = {round(x[int(i)], 6) for i in lw.original_PT[0]}
        analyzed_peaks = {round(lw.new_data[0][int(i)], 6) for i in lw.new_PT[0]}
        self.assertTrue(analyzed_peaks.issubset(original_peaks),
                        "analysis re-detection introduced false peaks")
        # With cutD=2 the first usable tooth is 15.75; all three analysis teeth stay.
        self.assertEqual(sorted(analyzed_peaks), [15.75, 16.76, 17.79])
        lw.getLuoGao()
        lw.getLuoJiajiao()
        lw.getLuoShuiping()
        self.assertGreater(lw.result[2], 1.0)
        self.assertLess(lw.result[2], 1.4)

    def test_current_example_full_measurement_keeps_periodic_thread(self):
        run_one = _BASE["run_one"]
        globals_ = run_one.__globals__
        old_loader = globals_["make_loader"]
        old_jianju = globals_["BASE"]["jianju"]

        def loader(_g, path):
            return lambda: read_current_csv(path)

        globals_["make_loader"] = loader
        globals_["BASE"]["jianju"] = 0.7
        try:
            rec = run_one(_MAIN, CURRENT_CSV, None, 1, 0.19)
        finally:
            globals_["make_loader"] = old_loader
            globals_["BASE"]["jianju"] = old_jianju

        self.assertTrue(rec["ok"], rec.get("error"))
        self.assertEqual(rec["peak_idx"], [512, 535, 569, 599, 628, 656, 683, 707, 730])
        self.assertEqual(rec["trough_idx"], [523, 554, 581, 608, 638, 666, 693, 718, 743])
        self.assertEqual(
            rec["plc_payload"],
            "E,0;1,1,1,1,1,0,0,0;102755,101648,100541,1106,988,11676,20377,11436",
        )

    def test_red_csv_full_chain_completes_with_filtered_trough(self):
        run_one = _BASE["run_one"]
        globals_ = run_one.__globals__
        old_loader = globals_["make_loader"]
        old_jianju = globals_["BASE"]["jianju"]

        def loader(_g, path):
            return lambda: read_current_csv(path)

        globals_["make_loader"] = loader
        globals_["BASE"]["jianju"] = 0.7
        try:
            rec = run_one(_MAIN, CSV, None, 1, 0.19)
        finally:
            globals_["make_loader"] = old_loader
            globals_["BASE"]["jianju"] = old_jianju

        self.assertTrue(rec["ok"], rec.get("error"))
        self.assertEqual(rec["peak_count"], 10)
        self.assertEqual(rec["trough_count"], 11)
        self.assertNotIn(204, rec["trough_idx"])
        self.assertEqual(
            rec["plc_payload"],
            "E,0;1,1,1,1,1,0,0,0;102405,101212,99979,1212,1008,15159,17494,15973",
        )


    def test_example51_ignores_short_entry_peak_before_thread_train(self):
        x, y = self._example51_data()
        lw = _MAIN["luowenClass"]([0.7, 2, 2, 0.19, 1, 100.0])
        lw.original_data = [x, y]
        lw.findPeakTrough()
        peak_x = [round(lw.original_data[0][int(i)], 2) for i in lw.original_PT[0]]
        trough_x = [round(lw.original_data[0][int(i)], 2) for i in lw.original_PT[1]]
        self.assertEqual(peak_x, [1.79, 2.64, 3.72, 4.63, 5.75, 6.79, 7.69, 8.71, 9.63, 10.75, 11.53])
        self.assertEqual(trough_x, [2.07, 3.17, 4.13, 5.28, 6.10, 7.20, 8.27, 9.14, 10.19, 11.14])

    def test_example51_cut_data_reuses_periodic_extrema_after_trim(self):
        x, y = self._example51_data()
        lw = _MAIN["luowenClass"]([0.7, 2, 2, 0.19, 1, 100.0])
        lw.original_data = [x, y]
        lw.findPeakTrough()
        lw.cutData()
        peak_x = [round(lw.new_data[0][int(i)], 2) for i in lw.new_PT[0]]
        trough_x = [round(lw.new_data[0][int(i)], 2) for i in lw.new_PT[1]]
        self.assertEqual(peak_x, [3.72, 4.63, 5.75])
        self.assertEqual(trough_x, [4.13, 5.28, 6.10])

    def test_example51_flank_window_stays_between_its_extrema(self):
        x, y = self._example51_data()
        lw = _MAIN["luowenClass"]([0.7, 2, 2, 0.19, 1, 100.0])
        lw.original_data = [x, y]
        lw.findPeakTrough()
        lw.cutData()
        lw.getLuoGao()
        lw.getLuoJiajiao()
        left = lw.new_data[0][lw.new_PT[1][0]]
        right = lw.new_data[0][lw.new_PT[0][1]]
        j2_x = lw.transition[0][2:4]
        self.assertGreaterEqual(min(j2_x), min(left, right))
        self.assertLessEqual(max(j2_x), max(left, right))

if __name__ == "__main__":
    unittest.main()
