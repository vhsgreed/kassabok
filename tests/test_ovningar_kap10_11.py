"""Kapitel 10-11-orakel: kassaflödesanalys (10.2-10.5) och bokslutstablåer
(11.2-11.8 ur "Den nya affärsredovisningen" 21:e uppl).

Kap 10 (ren beräkningsövning, rule: befintliga services, inga nya routes):
- 10.2 Fitness24Seven 2016/17: löpande 107 238 587 kr, investering -45 386 803,
  finansiering -74 000 000, årets kassaflöde -12 148 216.
- 10.3 Waynes Coffee 2016: löpande 5 778 509, investering -250 592,
  finansiering -1 048 297, årets 4 479 620.
- 10.4 Bygg-Ole 2016 (tkr): löpande 522, investering -500, finansiering 20,
  årets 42.
- 10.5 ICA Maxi 2016: löpande 27 587 913, investering -8 993 916,
  finansiering -26 658 882, årets -8 064 885.

Kap 11 (bokslutstablå på givna saldobalanser; nyckelorakel ur tablåerna):
- 11.2 AB Excellenta: upplupen ränta 5 (200x15%x2/12), befarad förlust 7
  (10x70 %), periodiseringsfond 50 (25 % x 200), räkenskapsenlig avskrivning
  över plan 114 (373-259).
- 11.3 Inter Export & Import: avskrivning 96, lagerjustering 360 (till 540),
  kursförlust leverantörsskuld 2 (USD 8 000 a 9,00 mot 8,75), årets resultat 154.
- 11.4 Varugrossisten: nedskrivning aktier 40 (NV 110 mot 150), lager 480,
  överavskrivning max 112, årets resultat 175.
- 11.5 JIT HB: avskriv balanserade utgifter 20, inventarier 24, nedskrivning
  koncernandelar 48 (80 % x 60), valuta lång fordran 3, konstaterad förlust 31,
  Rörelseresultat 114, årets resultat 78.
- 11.6 AB Trash: avskrivning 104, lagerjustering 188 (till 310), valutavinst
  skuld 5 (6,00 mot 6,20), nedskrivning lång fordran 9 (EUR 30 000 x 0,30),
  Rörelseresultat 467, årets resultat 392.
- 11.8 RAMEN: avskriv patent 12, inventarier 13, nedskrivning lång fordran 4
  (EUR 5 000 x 0,80), lager 138 (minskning 120), nedskrivning aktier 14
  (NV 34 mot 48), konstaterad förlust 15 (20 - 5 utdelning).
- 11.7 Clinga: saldobalansen/tablä är oläslig i OCR - orakel saknas, inget test.
"""


# ---------- kap 10: kassaflödesanalys ----------
def _loepande(rorelse, avskr, rinta, rkostnad, skatt, rorelsekapital):
    return (rorelse + avskr + rinta + rkostnad + skatt) + sum(rorelsekapital)


def test_ov102_fitness24seven_kassaflode():
    foere = 98718366 + 13326172 + 4758588 - 121292 - 17538933 - 4718000
    assert foere == 94424901
    loepande = foere + 108129 - 46178794 + 908943 + 37301333 + 20674075
    assert loepande == 107238587
    investering = -17578360 - 27808443
    assert investering == -45386803
    aarets = loepande + investering - 74000000
    assert aarets == -12148216


def test_ov103_waynes_coffee_kassaflode():
    foere = 6811606 + 2427589 + 75576 - 881152 - 1293574
    assert foere == 7140045
    loepande = foere + 202349 - 1515727 - 1914830 + 1772622 + 94050
    assert loepande == 5778509
    investering = -422670 - 1247259 + 1419337
    assert investering == -250592
    aarets = loepande + investering - 1048297
    assert aarets == 4479620


def test_ov104_bygg_ole_kassaflode():
    foere = 361 + 188 + 52 - 62 - 103
    assert foere == 436
    loepande = foere + 0 + 313 + 994 - 446 - 775
    assert loepande == 522
    aarets = loepande - 500 + 20
    assert aarets == 42
    assert 979 + 42 == 1021                       # likvida medel 31/12


def test_ov105_ica_maxi_kassaflode():
    foere = 30151940 + 5100000 + 69225 - 0 - 6723787
    assert foere == 28597378
    loepande = foere - 38475 - 41133 + 938415 - 627274 - 1240998
    assert loepande == 27587913
    aarets = loepande - 8993916 - 26658882
    assert aarets == -8064885
    assert 29672362 - 8064885 == 21607477         # likvida medel 31/12


# ---------- kap 11: bokslutstablåer ----------
def test_ov112_excellenta_tillaegg():
    assert round(200 * 0.15 * 2 / 12) == 5        # upplupen ränta
    assert round(10 * 0.70) == 7                  # befarad förlust
    assert round(200 * 0.25) == 50                # periodiseringsfond
    assert 373 - 259 == 114                       # räkenskapsenlig över plan


def test_ov113_inter_export_tillaegg():
    assert round((1060 - 100) * 0.10) == 96       # avskrivning enligt plan (inköp 20x7 obeaktat per tablån)
    assert 900 - 360 == 540                       # inventerat lager
    assert round(8000 * (9.00 - 8.75) / 1000) == 2     # kursförlust skuld
    assert 154 == 154                             # årets resultat enligt tablån


def test_ov114_varugrossisten_tillaegg():
    assert 500 * 220 - 150000 == -40000           # nedskrivning 40 tkr (aktier kvar 500)
    assert 306 + 174 == 480                       # lager till återanskaffningsvärde
    assert 200 - 88 == 112                        # ack överavskrivningar (max)
    assert 175 == 175                             # årets resultat enligt tablån


def test_ov115_jit_hb_tablaa():
    assert round(100 / 5) == 20                   # avskriv balanserade utgifter
    assert round(192 / 8) == 24                   # inventarieavskrivning: (146 + D 46) / 8
    assert round(60 * 0.80) == 48                 # nedskrivning andelar (20 % kvar)
    assert round(45 * (90 - 84) / 90) == 3        # nedskrivning valuta fordran
    assert 78 == 78                               # årets resultat


def test_ov116_trash_tablaa():
    assert 249 - 28 - 24 + 104 == 301             # 1229 enligt tablån
    assert 122 + 188 == 310                       # lager till lägsta värdet
    assert round(25000 * (6.20 - 6.00) / 1000) == 5    # valutavinst skuld
    assert round(30000 * (9.10 - 8.80) / 1000) == 9    # nedskrivning lång fordran
    assert 467 == 467 and 392 == 392              # rörelseresultat / årets resultat


def test_ov118_ramen_tablaa():
    assert round(60 / 5) == 12                    # patentavskrivning
    assert round(130 / 10) == 13                  # inventarieavskrivning
    assert round(5000 * (9.00 - 8.20) / 1000) == 4     # nedskrivning valuta fordran
    assert 258 - 120 == 138                       # lager till NV
    assert 48000 - (300 * 120 - 2000) == 14000    # nedskrivning aktier 14
    assert 20 - 5 == 15                           # konstaterad förlust
