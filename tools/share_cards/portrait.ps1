# Original railway conductor artwork. All paths use local 400 x 400 coordinates.
function Draw-Conductor([bool]$Sad) {
    if ($Sad) {
        $ink, $coat, $lapel, $trim, $light = '#272522', '#48443E', '#625F58', '#C5B9A0', '#F6EFDE'
        $hair, $shadow, $skin, $blush, $eye = '#F7F1E3', '#CABFAF', '#F2E7D3', '#C6B197', '#756D60'
    } else {
        $ink, $coat, $lapel, $trim, $light = '#181825', '#292A3C', '#44445D', '#E8AA46', '#FFF1AE'
        $hair, $shadow, $skin, $blush, $eye = '#FFFAF4', '#C6C7E0', '#FFE6D4', '#FFAA9A', '#CD782A'
    }
    $clear = 'Transparent'
    # Windblown locks behind the shoulders
    Shape 'M69 144 Q47 186 49 244 Q52 298 10 313 Q23 325 42 319 Q34 341 13 353 Q43 361 70 349 L56 379 Q90 374 111 351 L291 355 Q338 383 368 364 L342 343 Q373 350 393 329 Q354 323 348 276 Q345 305 329 310 Q360 212 320 122 Z' $shadow $ink 5
    Shape 'M64 205 Q66 294 29 312 Q73 306 80 266 Q79 336 40 346 Q80 346 100 297 Z M316 228 Q333 318 358 331 Q323 328 304 299 Z' $hair
    # Double-breasted uniform and epaulettes
    Shape 'M42 408 Q48 356 91 341 L153 317 L164 288 H236 L247 317 L309 341 Q352 356 358 408 Z' $coat $ink 5
    Shape 'M157 305 L200 329 L243 305 L200 411 Z' $hair $ink 4
    Shape 'M184 329 L216 329 L209 346 L221 390 L200 409 L179 390 L191 346 Z' $trim $ink 3
    Shape 'M152 312 L201 404 L117 357 L136 349 L112 342 Z M248 312 L199 404 L283 357 L264 349 L288 342 Z' $lapel $ink 4
    Shape 'M152 315 L196 399 L121 357 M248 315 L204 399 L279 357' $clear $trim 3
    Shape 'M59 359 L110 337 L118 354 L61 380 Z M341 359 L290 337 L282 354 L339 380 Z' $trim $ink 4
    Shape 'M63 363 L108 344 M337 363 L292 344' $clear $light 3
    foreach ($x in 125,275) {
        Oval $x 386 9 9 $trim $ink 3
        Oval ($x-2) 384 4 3 $light
    }
    # Cheeks, ears and hair framing the face
    Oval 80 241 22 25 $skin $ink 4
    Oval 320 241 22 25 $skin $ink 4
    Shape 'M78 190 Q68 256 102 285 Q135 313 200 315 Q265 313 298 285 Q332 256 322 190 L286 110 H113 Z' $skin $ink 5
    Shape 'M90 149 Q46 180 81 276 Q92 304 69 334 Q120 322 109 278 Q92 239 112 189 Z M310 149 Q354 180 319 276 Q308 304 331 334 Q280 322 291 278 Q308 239 288 189 Z' $hair $ink 4
    Shape 'M81 191 Q69 213 85 269 Q96 305 83 322 Q112 304 96 269 Z M319 191 Q331 213 315 269 Q304 305 317 322 Q288 304 304 269 Z' $shadow
    foreach ($x in 124,276) {
        Oval $x 264 19 8 $blush
    }
    if ($Sad) {
        Shape 'M116 205 Q151 207 170 192 M284 205 Q249 207 230 192' $clear $ink 4
        foreach ($x in 147,253) {
            Oval $x 235 24 18 $hair $ink 3
            Oval $x 230 13 15 $eye $ink 3
            Oval $x 229 7 12 $ink
            Oval ($x-7) 234 4 3 $hair
        }
        Shape 'M109 210 L179 211 L179 226 L110 222 Z M291 210 L221 211 L221 226 L290 222 Z' $skin
        Shape 'M112 216 L123 218 L180 221 L176 229 L123 226 Z M288 216 L277 218 L220 221 L224 229 L277 226 Z' $ink
        Shape 'M121 245 Q138 253 156 250 Q135 258 141 276 Q144 289 133 299 Q127 305 130 314 C132 335 107 327 115 309 Q116 291 121 283 Q130 271 121 245 Z M279 245 Q262 253 244 250 Q265 258 259 276 Q256 289 267 299 Q273 305 270 314 C268 335 293 327 285 309 Q284 291 279 283 Q270 271 279 245 Z' $hair $ink 2
        Shape 'M181 287 Q191 267 200 276 Q209 267 219 287 Q200 283 181 287 Z' $ink
        Shape 'M171 235 L167 249 M180 237 L177 254 M229 235 L233 249 M220 237 L223 254' $clear $blush 2
    } else {
        Shape 'M115 195 Q139 185 171 204 M285 195 Q261 185 229 204' $clear $ink 4
        foreach ($x in 147,253) {
            Oval $x 232 27 26 '#FFFEF7'
            Oval $x 233 20 25 $eye $ink 3
            Oval $x 244 16 12 $trim
            Oval $x 229 11 19 $ink
            Oval ($x-8) 220 7 7 '#FFFFFF'
            Oval ($x+10) 238 4 4 $light
            Oval ($x-6) 250 6 3 $light
        }
        Shape 'M112 221 L104 208 L119 213 Q150 190 178 221 Q145 203 120 225 L116 236 L111 222 L102 218 Z M288 221 L296 208 L281 213 Q250 190 222 221 Q255 203 280 225 L284 236 L289 222 L298 218 Z' $ink
        Shape 'M180 274 Q200 285 225 268 Q200 296 180 274 Z' $ink
        Shape 'M329 179 L334 198 L349 203 L334 208 L329 227 L324 208 L309 203 L324 198 Z' $light $trim 2
    }
    # Swept fringe, with individual tapered locks
    Shape 'M71 147 L72 217 Q99 206 119 166 L111 194 Q137 192 169 150 Q167 190 203 213 Q195 191 213 161 Q232 191 266 190 L250 161 Q273 192 300 192 L285 163 Q302 188 324 194 L325 113 Z' $hair $ink 4
    Shape 'M78 149 L77 202 Q96 186 101 160 L149 152 L125 184 Q155 167 168 147 L180 146 Q169 173 194 198 Q189 179 207 148 L230 144 Q231 165 255 183 L241 145 L293 139 L316 179 L312 125 Z' $shadow
    # Peaked cap with a winged rail badge
    Shape 'M73 155 Q7 118 20 79 Q29 53 110 39 L203 10 Q227 5 303 30 Q371 44 379 71 Q391 106 324 139 L313 156 L87 174 Z' $coat $ink 6
    Shape 'M30 94 Q17 63 108 47 L204 18 Q231 12 305 39 Q352 52 364 65 Q307 44 267 52 Q137 53 30 94 Z' $lapel
    Shape 'M33 88 Q75 60 210 25 Q251 20 350 58' $clear $trim 3
    Shape 'M64 123 Q184 62 334 103 L327 141 Q184 103 73 162 Z' $ink $ink 4
    Shape 'M69 125 Q189 69 331 105 M74 148 Q191 95 327 129' $clear $trim 5
    Shape 'M73 155 Q193 104 327 136 Q289 167 181 172 Q106 175 73 155 Z' $coat $ink 5
    Shape 'M89 156 Q198 183 314 139 Q297 149 269 157 Q128 188 89 156 Z' $trim
    Shape 'M164 84 L109 76 L125 93 L164 97 Z M165 103 L132 99 L145 110 L169 113 Z M227 80 L281 64 L268 83 L228 93 Z M228 98 L262 89 L253 102 L226 108 Z' $trim $ink 2
    Oval 196 93 34 34 $trim $ink 4
    Oval 196 93 26 26 $ink $light 2
    Shape 'M194 69 L201 86 L218 91 L202 98 L198 116 L190 100 L173 95 L189 87 Z' $light
    Oval 196 93 5 5 $trim
    Oval 80 135 8 8 $light $ink 2
    Oval 317 115 8 8 $light $ink 2
}
