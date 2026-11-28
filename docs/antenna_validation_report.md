# Antenna engine validation report (generated)

| # | Check | Expected | Actual | Abs. error | Rel. error % | Tolerance | Result |
|---|---|---:|---:|---:|---:|---:|---|
| 1 | Peak gain on boresight (mech 3, elec 5) | 17.0000 dB | 17.0000 dB | 0.00e+00 | 0 | 1e-09 | PASS |
| 2 | Gain at +HBW/2 (32.5 deg) = peak - 3 dB | 14.0000 dB | 14.0000 dB | 0.00e+00 | 0 | 1e-09 | PASS |
| 3 | Gain at VBW/2 below beam (tilt+5) = peak - 3 dB | 14.0000 dB | 14.0000 dB | 0.00e+00 | 0 | 1e-09 | PASS |
| 4 | Front-to-back at 180 deg = peak - A_m | -13.0000 dB | -13.0000 dB | 0.00e+00 | 0 | 1e-09 | PASS |
| 5 | Side lobe at 100 deg = peak - 12(100/65)^2 | -11.4024 dB | -11.4024 dB | 0.00e+00 | 0 | 1e-09 | PASS |
| 6 | Azimuth wrap: bearing 1 / az 359  vs  bearing 2 / az 0 | 16.9886 dB | 16.9886 dB | 0.00e+00 | 0 | 1e-12 | PASS |
| 7 | Max |new - V3 legacy| at mech tilt 0 (20000 random directions) | 0.0000 dB | 0.0000 dB | 1.42e-14 | nan | 1e-09 | PASS |
| 8 | Mech tilt 6 deg: peak depression at 0 deg off axis (tan d = cos(dphi) tan(tau)) | 6.0000 deg | 6.0000 deg | 5.17e-12 | 8.62e-11 | 0.011 | PASS |
| 9 | Mech tilt 6 deg: peak depression at 60 deg off axis (tan d = cos(dphi) tan(tau)) | 3.0082 deg | 3.0100 deg | 1.75e-03 | 0.0583 | 0.011 | PASS |
| 10 | Mech tilt 6 deg: peak depression at 90 deg off axis (tan d = cos(dphi) tan(tau)) | 0.0000 deg | -0.0000 deg | 3.98e-12 | 1.08e+06 | 0.011 | PASS |
| 11 | Mech tilt 6 deg: peak depression at 180 deg off axis (tan d = cos(dphi) tan(tau)) | -6.0000 deg | -6.0000 deg | 2.78e-12 | 4.64e-11 | 0.011 | PASS |
| 12 | Elec tilt 6 deg: peak depression at 90 deg off axis (azimuth independent) | 6.0000 deg | 6.0000 deg | 5.17e-12 | 8.62e-11 | 0.011 | PASS |
| 13 | Cut pattern (1 deg table): measured HBW | 65.0000 deg | 64.9500 deg | 5.00e-02 | 0.0769 | 0.2 | PASS |
| 14 | Cut pattern (1 deg table): measured VBW | 10.0000 deg | 10.0000 deg | 0.00e+00 | 0 | 0.2 | PASS |
| 15 | Cut pattern: measured front-to-back | 30.0000 dB | 30.0000 dB | 0.00e+00 | 0 | 0.05 | PASS |
| 16 | Coverage engine: RSRP(front) - RSRP(back) at equal distance = F/B | 30.0000 dB | 30.0000 dB | 0.00e+00 | 0 | 0.001 | PASS |

**16/16 passed.** Reference oracle: closed-form expressions (3GPP pattern form, tan d = cos(dphi) tan(tau)) and the unmodified V3 `sector_pattern_db`.
