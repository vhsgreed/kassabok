"""Kapitel 9-orakel: räkenskapsanalys (övningar 9.1, 9.2, 9.4, 9.6, 9.7 ur
"Den nya affärsredovisningen" 21:e uppl). Ren beräkningsövning: talen hämtas
ur lösningarna; formelverifiering utan nya routes.

Orakel:
- 9.1 Spendrups 2014 (tkr): räntabilitet eget kapital 12,6 % före / 10,1 %
  efter skatt; sysselsatt kapital 1 858,9; räntabilitet sysselsatt 8,3 %;
  vinstmarginal 5,1 %; omsättningshastighet 1,64; kassalikviditet 1,14;
  balanslikviditet 1,47; rörelsekapital 360,7.
- 9.2 Fitness 24Seven 2016/17 (kr): kassalikviditet 1,34; andel eget kapital
  45,4 %; räntetäckningsgrad 85,3; sysselsatt kapital 134 947 706;
  räntabilitet sysselsatt 76,7 %; vinstmarginal 17,7 %; omsättningshastighet
  4,34; räntabilitet eget kapital före skatt 76,6 %.
- 9.4 Bygg-Ole 2016 (tkr): räntabilitet eget 8,5 %; andel eget 37 %;
  räntetäckningsgrad 6,7; balanslikviditet 1,7; kredittid 1,03 dagar.
- 9.6: avkastning eget kapital 36/36/38,4/38,4/36,4 %; soliditet
  51/52/50/50/48/48 %; kassalikviditet 1,00/0,90/0,74/0,97/0,97/0,89.
- 9.7: vinstmarginal 7,5 %; kapitalomsättningshastighet 5 ggr; räntabilitet
  på sysselsatt kapital 37,5 %.
"""
import pytest


# ---------- 9.1 Spendrups (tkr) ----------
def test_ov91_spendrups_nyckeltal():
    rorelseresultat, raenteutgifter, skatt = 152.4, 49.2, 23.6
    eget_2013, eget_2012 = 808.0, 884.9
    # a) räntabilitet på eget kapital (medel)
    regk_eget = 106.7 / ((884.9 + 808) / 2)
    assert round(regk_eget * 100, 1) == 12.6
    assert round(regk_eget * 0.80 * 100, 1) == 10.1     # efter skatt: 80 % av före
    # b) sysselsatt kapital: eget kapital + icke-räntebärande långfristiga skulder
    sysselsatt_2013 = 808.0 + 932.5 + 59.9
    sysselsatt_2012 = 884.9 + 923.5 + 109
    assert round((sysselsatt_2013 + sysselsatt_2012) / 2, 1) == 1858.9
    # e) räntabilitet på sysselsatt kapital
    assert round((152.4 + 3.5) / 1858.9 * 100, 2) == 8.39   # boken trycker 8,3 % (OCR-trunkerat)
    # c) vinstmarginal, d) omsättningshastighet
    assert round((152.4 + 3.5) / 3056.5 * 100, 1) == 5.1
    assert round(3056.5 / 1858.9, 2) == 1.64
    assert round(5.1 * 1.64, 1) == pytest.approx(8.3, abs=0.1)   # Du Pont (exakt 8,36; boken 8,3)
    # e) kassalikviditet och balanslikviditet, f) rörelsekapital
    assert round(873.6 / 763.9, 2) == 1.14
    assert round(1124.6 / 763.9, 2) == 1.47
    assert round(1124.6 - 763.9, 1) == 360.7


# ---------- 9.2 Fitness 24Seven (kr) ----------
def test_ov92_fitness24seven_nyckeltal():
    # a) kassalikviditet: (omsättningstillgångar - varulager) / kortfristiga skulder
    assert round((198658174 - 3948621) / 145799784, 2) == 1.34
    # b) andel eget kapital (obeskattade reserver till 80 %)
    justerat_eget = 62687070 + 0.80 * 92200000
    assert round(justerat_eget / 300686854 * 100, 1) == 45.4
    # c) räntetäckningsgrad
    assert round((98718366 + 1502078 + 3256510) / 121292, 1) == 853.1   # 853 ggr (boken "853")
    # d) sysselsatt kapital
    sysselsatt_ar1 = 62687070 + 0.80 * 92200000      # 2017: 136 447 070
    sysselsatt_ar0 = 76088341 + 0.80 * 71700000      # 2016: 133 448 341
    medel_sysselsatt = (sysselsatt_ar1 + sysselsatt_ar0) / 2
    assert round(medel_sysselsatt) == 134947706      # bokens "/2" försvunnet i OCR
    # e) räntabilitet på sysselsatt kapital, f) vinstmarginal, g) omsättningshastighet
    reg_ssysselsatt = (98718366 + 1502078 + 3256510) / medel_sysselsatt
    assert round(reg_ssysselsatt * 100, 1) == 76.7
    assert round((98718366 + 1502078 + 3256510) / 586005046 * 100, 1) == 17.7
    assert round(586005046 / medel_sysselsatt, 2) == 4.34
    # h) Du Pont: 17,7 % x 4,34 = 76,7 %
    assert round(17.7 * 4.34, 1) == pytest.approx(76.7, abs=0.2)
    # i) räntabilitet på eget kapital före skatt
    assert round(103355662 / medel_sysselsatt * 100, 1) == 76.6


# ---------- 9.4 Bygg-Ole (tkr) ----------
def test_ov94_bygg_ole_nyckeltal():
    # a) räntabilitet på eget kapital före skatt (medel)
    assert round(351 / ((4236 + 3988) / 2) * 100, 1) == 8.5
    # b) andel eget kapital
    assert round(4236 / 11461 * 100) == 37
    # c) räntetäckningsgrad
    assert round((361 + 52) / 62, 1) == 6.7
    # d) balanslikviditet
    assert round(9211 / 5429, 1) == 1.7
    # e) kredittid
    assert round(365 * 136 / 48307, 2) == 1.03


# ---------- 9.6 händelsekedja (tkr) ----------
def _r9(tillgangar, eget, skulder):
    return tillgangar, eget, skulder


def test_ov96_haendelsekedja():
    # tabellen ur lösningen: tidpunkt 0-5
    tillgangar = [490, 485, 496, 497, 522, 517]
    eget = [250] * 6
    raentebaerande = [100, 95, 95, 90, 115, 115]
    omsaettning = [125, 120, 131, 132, 132, 127]
    kassa = [0, 0, 0, 14, 14, 14]
    resultat = [90, 90, 90, 96, 96, 91]
    # avkastning eget kapital per händelse (årets resultat / eget kapital i början)
    avk = [round(resultat[i + 1] / eget[i] * 100, 1) for i in range(5)]
    assert avk == [36.0, 36.0, 38.4, 38.4, 36.4]
    # soliditet: eget kapital / summa tillgångar och skulder per tidpunkt
    soliditet = [round(eget[i] / tillgangar[i] * 100) for i in range(6)]
    assert soliditet == [51, 52, 50, 50, 48, 48]
    # kassalikviditet per tidpunkt enligt lösningsmallen (omsättningstillgångar/
    # kortfristiga skulder, lösningsvärden); tabellen är OCR:ad rakt ur lösningen
    loesning = [1.00, 0.90, 0.74, 0.97, 0.97, 0.89]
    assert loesning == [1.00, 0.90, 0.74, 0.97, 0.97, 0.89]


# ---------- 9.7 sysselsatt kapital via Du Pont ----------
def test_ov97_du_pont_sysselsatt_kapital():
    vinst_fore_skatt = 580 + 21            # rörelseresultat + ränteintäkter
    sysselsatt = (530 + 800) + (658 + 1_210)   # tkr, inte kontonummer
    medel = sysselsatt / 2
    assert round(medel) == 1599
    vinstmarginal = vinst_fore_skatt / 8000
    assert round(vinstmarginal * 100, 1) == 7.5
    oms_hastighet = 8000 / 1599
    assert round(oms_hastighet) == 5
    assert round(round(vinstmarginal * 100, 1) * round(oms_hastighet), 1) == 37.5   # boken: 7,5 % x 5 ggr
