# Railway insignia. 200 x 200 local units, optical centre (100,100).
# The caller owns the background and any frame around the insignia.
function Draw-Badge($kind, $accent, $bg, $light) {
    switch ($kind) {
        'crown' {
            Shape 'M25,62 L69,92 100,35 131,92 175,62 151,137 Q100,123 49,137Z' $accent
            Shape 'M40,82 L60,125 75,110Z M160,82 L140,125 125,110Z M100,52 L100,120 121,94Z' $light
            Shape 'M100,66 L116,95 100,117 84,95Z' $bg
            Shape 'M100,79 L108,95 100,106 92,95Z' $light
            Oval 100 28 9 9 $light $accent 3
            foreach ($x in 22,178) { Oval $x 56 7 7 $light $accent 3 }
            Shape 'M48,144 Q100,130 152,144 L150,161 Q100,148 50,161Z' $accent
            Shape 'M50,168 Q100,155 150,168' Transparent $light 4
            foreach ($x in 71,100,129) { Oval $x 147 3 3 $bg }
        }
        'egg' {
            Shape 'M100,22 C64,22 34,93 34,122 C34,157 62,181 100,181 C138,181 166,157 166,122 C166,93 136,22 100,22Z' $accent
            Shape 'M43,97 L70,110 86,88 111,108 135,81 158,99 L161,112 136,96 111,123 88,103 72,126 40,108Z' $bg
            Shape 'M58,84 Q67,51 90,39 Q72,63 69,87Z' $light
            Oval 79 143 17 17 $bg
            Oval 121 143 17 17 $bg
            foreach ($x in 79,121) { Oval $x 143 11 11 $light }
            Star 150 44 24 $light
            Star 37 61 14 $accent
        }
        'bolt' {
            Oval 100 100 62 62 Transparent $accent 4
            Shape 'M24,84 H56 M15,98 H43 M28,112 H51 M144,88 H172 M155,102 H185 M141,116 H173' Transparent $light 5
            Shape 'M107,16 H151 L114,80 H157 L66,187 86,116 H47Z' $accent $bg 5
            Shape 'M112,26 H132 L84,98 H64Z M133,91 L84,154 114,104Z' $light
            Star 49 43 18 $light
            Star 153 156 17 $light
        }
        'anchor' {
            Oval 100 42 23 23 Transparent $accent 11
            Oval 100 42 12 12 Transparent $light 3
            Shape 'M93,62 H107 L111,149 Q139,147 154,123 L139,120 174,94 180,139 167,130 C149,166 119,162 100,185 C81,162 51,166 33,130 L20,139 26,94 61,120 46,123 Q61,147 89,149Z' $accent
            Shape 'M48,75 H152 L147,87 H53Z' $accent
            foreach ($x in 48,152) { Oval $x 81 8 8 $light $accent 3 }
            Rule 100 90 100 148 $bg 4
            Star 100 158 13 $light
            Shape 'M50,108 Q100,139 150,108' Transparent $light 3
        }
        'compass' {
            Oval 100 100 70 70 Transparent $accent 5
            Oval 100 100 56 56 Transparent $accent 2
            for ($i=0; $i -lt 32; $i++) {
                Turn (11.25*$i) 100 100
                if ($i%8 -eq 0) {
                    Shape 'M100,12 L112,35 H88Z' $accent
                } elseif ($i%4 -eq 0) {
                    Rule 100 36 100 53 $light 4
                } else { Rule 100 36 100 41 $accent 2 }
                $dc.Pop()
            }
            Turn 31 100 100
            Shape 'M100,30 L122,100 100,170 78,100Z' $accent $bg 3
            Shape 'M100,37 L100,100 H80Z M100,163 V100 H120Z' $light
            Oval 100 100 11 11 $bg $accent 3
            Oval 100 100 5 5 $light
            $dc.Pop()
        }
        'train' {
            Shape 'M63,135 L20,181 H42 L81,135Z M137,135 L180,181 H158 L119,135Z' $accent
            Rule 57 158 143 158 $accent 5
            Rule 44 172 156 172 $accent 6
            Shape 'M43,122 V54 Q43,20 100,20 Q157,20 157,54 V122 L141,141 H59Z' $accent
            Shape 'M53,89 L57,59 Q58,52 67,52 H133 Q142,52 143,59 L147,89Z' $bg
            Rule 100 48 100 92 $accent 5
            Shape 'M61,81 L78,58 H88 L71,81Z M109,81 L126,58 H136 L119,81Z' $light
            Box 80 32 40 10 $bg
            foreach ($x in 64,136) { Oval $x 112 11 11 $light $bg 4 }
            Star 100 115 18 $bg
            Shape 'M16,71 H34 V83 H26Z M16,92 H34 V103 H25Z M184,71 H166 V83 H174Z M184,92 H166 V103 H175Z' $accent
        }
        'moon' {
            Shape 'M117,23 A79,79 0 1 0 177,126 A62,62 0 0 1 117,23Z' $accent
            Shape 'M50,66 C26,124 71,173 135,156 C67,191 13,120 50,66Z' $light
            Star 134 76 40 $light
            Star 170 42 16 $accent
            Star 96 101 13 $light
            Oval 61 122 6 6 Transparent $bg 3
            Oval 51 104 3 3 $bg
            Oval 85 143 4 4 $bg
        }
        'clover' {
            Shape 'M99,102 Q106,174 164,185 L171,172 Q118,164 109,104Z' $accent
            foreach ($angle in 0,90,180,270) {
                Turn $angle 100 94
                Shape 'M100,94 C90,81 48,54 66,29 Q80,12 100,33 Q120,12 134,29 C152,54 110,81 100,94Z' $accent $bg 3
                Shape 'M100,80 Q109,45 86,33 Q61,38 100,80Z' $light
                Rule 100 81 100 50 $bg 3
                $dc.Pop()
            }
            Oval 100 94 13 13 $bg
            Star 100 94 11 $light
            Star 156 37 15 $light
            Star 44 150 14 $light
        }
        'sun' {
            for ($i=0; $i -lt 12; $i++) {
                Turn ($i*30) 100 100
                Shape 'M100,13 L109,44 100,50 91,44Z' $accent
                Shape 'M100,18 V46 L93,43Z' $light
                Turn 15 100 100
                Rule 100 33 100 47 $accent 3
                $dc.Pop(); $dc.Pop()
            }
            Oval 100 100 45 45 $accent
            Oval 100 100 37 37 Transparent $bg 3
            Shape 'M100,68 Q102,97 132,100 Q102,103 100,132 Q97,103 68,100 Q97,97 100,68Z' $bg
            Oval 100 100 6 6 $light
        }
        'medal' {
            Shape 'M62,99 L31,176 61,164 78,186 102,117 122,186 139,164 169,176 138,99Z' $accent
            Shape 'M76,111 L55,161 M124,111 L145,161' Transparent $bg 4
            Oval 100 83 64 64 $bg $accent 6
            for ($i=0; $i -lt 32; $i++) {
                Turn ($i*11.25) 100 83
                Rule 100 23 100 32 $accent 4
                $dc.Pop()
            }
            Oval 100 83 47 47 $accent
            Shape 'M100,43 L111,69 140,72 118,91 125,119 100,104 75,119 82,91 60,72 89,69Z' $bg
            Shape 'M100,54 V84 L73,75 92,74Z M100,84 L116,108 112,89 125,77Z' $light
        }
        'heart' {
            Shape 'M100,176 C85,157 19,120 19,76 C19,31 69,12 100,54 C131,12 181,31 181,76 C181,120 115,157 100,176Z' $accent
            Shape 'M34,76 Q41,29 81,50 Q50,47 43,82Z' $light
            Shape 'M26,99 H65 L82,69 102,122 118,88 131,99 H174' Transparent $bg 7
            Star 147 58 18 $light
            Star 122 133 11 $light
        }
        'storm' {
            Shape 'M48,118 A31,31 0 0 1 46,56 A48,48 0 0 1 138,61 A30,30 0 1 1 151,118Z' $accent
            Shape 'M58,57 Q81,8 120,48 Q91,29 72,57Z M29,87 Q26,64 54,66 Q39,72 38,87Z' $light
            Shape 'M93,83 H130 L105,119 H128 L70,185 85,136 H61Z' $light $bg 5
            Shape 'M39,133 L21,158 M59,143 L44,165 M155,133 L135,162 M178,133 L166,151' Transparent $accent 6
            Star 161 41 16 $light
        }
        'diamond' {
            Shape 'M17,82 L54,38 H146 L183,82 100,174Z' $accent
            Shape 'M21,82 H179 M54,38 L68,82 100,38 132,82 146,38 M68,82 L100,171 132,82' Transparent $bg 4
            Shape 'M28,78 L53,46 62,78Z M76,77 L100,45 124,77Z M74,87 L100,158 V87Z M138,91 L166,88 123,138Z' $light
            Star 154 41 27 $light
            Star 52 148 17 $light
            Star 30 126 9 $accent
        }
        'planet' {
            Turn -27 100 100
            Oval 100 100 92 23 Transparent $accent 6
            Oval 100 100 60 60 $accent $bg 4
            Shape 'M52,85 Q67,44 108,52 Q79,57 73,85Z' $light
            Shape 'M44,109 C68,118 134,118 156,109 L151,128 C122,140 78,140 49,128Z' $bg
            Shape 'M8,100 A92,23 0 0 0 192,100' Transparent $light 6
            Shape 'M61,140 Q100,149 139,140' Transparent $bg 3
            $dc.Pop()
            Star 44 51 24 $light
            Star 164 144 20 $accent
            Oval 130 27 6 6 $light
            Oval 79 176 4 4 $light
        }
        default { throw "Unknown badge kind: $kind" }
    }
}
