using namespace System.Windows
using namespace System.Windows.Media
using namespace System.Windows.Media.Imaging

param([string]$DataFile = "$PSScriptRoot/sample.json",
      [string]$OutputDir = "$PSScriptRoot/output")
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationCore,PresentationFramework,WindowsBase
. "$PSScriptRoot/portrait.ps1"
$data = Get-Content -LiteralPath $DataFile -Raw -Encoding utf8 | ConvertFrom-Json
$null = New-Item -ItemType Directory -Force -Path $OutputDir
. "$PSScriptRoot/drawing.ps1"
function Draw-Gold($row) {
    $night='#091720'; $gold='#E9C482'; $pale='#FFF0C7'; $muted='#AD8958'
    $foil=[LinearGradientBrush]::new()
    $foil.EndPoint=[Point]::new(0,1)
    foreach($pair in @(@(0,'#B47630'),@(.34,'#FFF2BD'),@(.50,'#FFE29B'),@(.74,'#CB8738'),@(1,'#FFE5A6'))){
        $foil.GradientStops.Add([GradientStop]::new((Ink $pair[1]).Color,$pair[0]))
    }
    Box 0 0 1080 1440 $night
    Box 22 22 1036 1396 Transparent $gold 3
    Box 34 34 1012 1372 Transparent $muted 1
    foreach($i in 0..3){
        MoveTo @(34,1046,1046,34)[$i] @(34,34,1406,1406)[$i]
        Turn ($i*90) 0 0
        Shape 'M0,116 V0 H116 L88,16 H49 L16,49 V88Z M0,63 L63,0 H0Z' $gold
        Star 19 19 14 $gold
        $dc.Pop(); $dc.Pop()
    }
    Emblem 540 90 $gold $night
    TypeLine 'A U R A    /    R E S O N A N C E' 257 92 17 $gold 'Georgia' 288
    TypeLine 'L U C K    C E R T I F I C A T E' 822 92 17 $gold 'Georgia' 288
    TypeLine '欧 皇 鉴 定 证 书' 540 197 78 $pale 'SimSun' 888 $true
    Rule 95 275 985 275 $muted
    Rule 128 282 952 282 $muted 1
    Star 540 278 23 $gold
    # Radial engraving behind the conductor.
    $sun=[RadialGradientBrush]::new((Ink '#DDA75B').Color,(Ink '#5D3922').Color)
    Oval 755 539 223 223 $sun $gold 3
    Oval 755 539 232 232 Transparent $muted 1
    for($i=0;$i -lt 120;$i++){
        Turn ($i*3) 755 539
        Rule 755 322 755 450 '#64FFDB91' 1.5
        $dc.Pop()
    }
    $dc.PushClip([EllipseGeometry]::new([Point]::new(755,539),221,221))
    MoveTo 531 332
    Zoom 1.12
    Draw-Conductor $false
    $dc.Pop(); $dc.Pop(); $dc.Pop()
    foreach($s in @(@(553,388,31),@(960,653,33),@(995,369,15),@(487,559,16),@(596,711,22),@(132,378,17),@(434,378,17))){
        Star $s[0] $s[1] $s[2] $pale
    }
    MoveTo 282 370
    Shape 'M-56,-22 L-26,0 L0,-35 L26,0 L56,-22 L42,18 H-42Z M-40,24 H40 V30 H-40Z' $foil
    $dc.Pop()
    TypeLine $row.rank 282 490 174 $foil 'Georgia' 396 $true
    TypeLine $row.title 282 632 76 $pale 'SimSun' 405 $true
    Rule 130 710 434 710 $muted
    Star 282 710 19 $gold
    Shape 'M64,840 L98,806 H982 L1016,840 V1154 L982,1188 H98 L64,1154Z' '#10252F' $muted 2
    TypeLine '平 均 每 个 五 星 所 需 抽 数' 540 859 31 $gold
    TypeLine (Average $row) 498 947 151 $foil 'Times New Roman' 494 $true
    TypeLine '抽' 785 970 50 $gold 'SimSun' 80 $true
    Rule 112 1041 968 1041 $muted 1
    $rate=if($row.total){($row.five*100.0/$row.total).ToString('F2',$culture)+'%'}else{'—'}
    $values=@($row.total.ToString('N0',$culture),$row.five,$rate)
    for($i=0;$i -lt 3;$i++){
        $x=238+302*$i
        TypeLine $values[$i] $x 1091 52 $pale 'Times New Roman' 270 $true
        TypeLine @('累计招募','五星乘员','五星出货率')[$i] $x 1149 25 $gold
        if($i -lt 2){Rule ($x+151) 1070 ($x+151) 1154 $muted 1}
    }
    for($x=54;$x -lt 1025;$x+=22){Rule $x 1225 ($x+11) 1225 $muted 2}
    TypeLine $row.quote 540 1278 35 $pale 'KaiTi' 912
    Barcode 420 1323 $gold
    TypeLine 'A U R A   R E S O N A N C E' 540 1380 17 $gold 'Georgia'
}
function Draw-Relief($row) {
    $red='#AC3024'; $black='#2C2923'; $paper='#F5ECD7'
    Box 0 0 1080 1440 $paper
    $rng=[Random]::new(86)
    for($i=0;$i -lt 6200;$i++){
        Box ($rng.Next(1080)) ($rng.Next(1440)) ($rng.Next(1,5)) 1 '#12744F25'
    }
    Box 27 24 1026 1392 Transparent '#977E59' 1
    foreach($x in 48,1032){
        for($y=58;$y -lt 1400;$y+=49){Oval $x $y 7 7 '#DECFB4' '#BCAA88' 1}
    }
    Emblem 540 85 $black $paper
    TypeLine 'AURA   /   RESONANCE' 222 87 19 $black 'Georgia' 270 $true
    TypeLine 'FORM    AR – 074' 853 87 20 $black 'Georgia' 270 $true
    TypeLine '铁路乘员招募保障委员会' 540 163 39 $black 'SimSun' 900 $true
    Rule 80 208 1000 208 $red 6
    Rule 80 219 1000 219 $red 2
    TypeLine '特困列车长救济申请表' 540 288 82 $black 'SimSun' 930 $true
    Box 80 360 920 947 Transparent $black 4
    Rule 305 360 305 661 $black
    Rule 661 360 661 661 $black
    for($i=0;$i -lt 3;$i++){
        $y=410+100*$i
        TypeLine @('申 请 人','困难等级','致贫原因')[$i] 192 $y 38 $black 'SimSun' 202 $true
        TypeLine @($row.name,$row.level,$row.cause)[$i] 483 $y 46 $black 'KaiTi' 322
        if($i -lt 2){Rule 80 ($y+50) 661 ($y+50) $black}
    }
    Turn -4 830 510
    Box 692 371 286 298 '#40000000'
    Box 685 365 286 298 '#FFFBEE' '#B3A684' 1
    Box 698 378 260 266 '#D3C7AE'
    $dc.PushClip([RectangleGeometry]::new([Rect]::new(698,378,260,266)))
    MoveTo 698 384
    Zoom .65
    Draw-Conductor $true
    $dc.Pop(); $dc.Pop(); $dc.Pop()
    Turn -17 720 374
    Box 650 357 140 34 '#B6DBC9A0'
    $dc.Pop()
    Turn -26 946 649
    Box 885 628 122 36 '#B6DBC9A0'
    $dc.Pop(); $dc.Pop()
    Rule 80 661 1000 661 $black 3
    TypeLine '平均每个五星所需抽数' 540 716 43 $black 'SimSun' 850 $true
    TypeLine (Average $row) 478 835 166 $red 'Times New Roman' 504 $true
    TypeLine '抽' 795 848 80 $red 'SimSun' 103 $true
    Rule 80 937 1000 937 $black 3
    Rule 80 1006 1000 1006 $black 2
    Rule 80 1094 1000 1094 $black 3
    $values=@(($row.total.ToString('N0',$culture)+' 抽'),("$($row.five) 名"),("$($row.doubles) 次"))
    for($i=0;$i -lt 3;$i++){
        $x=234+$i*306
        TypeLine @('累计招募','五星乘员','双黄次数')[$i] $x 972 35 $black 'SimSun' 270 $true
        TypeLine $values[$i] $x 1047 47 $black 'Microsoft YaHei' 270 $true
        if($i -lt 2){Rule ($x+153) 937 ($x+153) 1094 $black}
    }
    TypeLine '鉴定意见' 189 1136 36 $black 'SimSun' 200 $true
    foreach($y in 1221,1286){Rule 108 $y 960 $y '#867B66' 1}
    TypeLine $row.opinion[0] 392 1191 42 $black 'STXingkai' 560
    TypeLine $row.opinion[1] 372 1253 42 $black 'STXingkai' 530
    Turn -11 838 1202
    $dc.PushOpacity(.88)
    Box 696 1124 284 156 Transparent $red 6
    Box 704 1132 268 140 Transparent $red 2
    TypeLine '情况属实' 838 1169 53 $red 'SimSun' 244 $true
    Rule 717 1201 959 1201 $red 2
    TypeLine '建议救济' 838 1235 53 $red 'SimSun' 244 $true
    $dc.Pop(); $dc.Pop()
    TypeLine '招募救济存根联' 213 1361 26 $black 'FangSong'
    Barcode 420 1345 $black
    TypeLine 'AURA RESONANCE' 858 1361 22 $black 'Georgia' 248 $true
}
foreach($kind in 'gold','relief'){
    $visual=[DrawingVisual]::new()
    $dc=$visual.RenderOpen()
    try {
        if($kind -eq 'gold'){Draw-Gold $data.gold}else{Draw-Relief $data.relief}
    } finally {$dc.Close()}
    $bitmap=[RenderTargetBitmap]::new(1080,1440,96,96,[PixelFormats]::Pbgra32)
    $bitmap.Render($visual)
    $encoder=[PngBitmapEncoder]::new()
    $encoder.Frames.Add([BitmapFrame]::Create($bitmap))
    $path=Join-Path $OutputDir "$kind.png"
    $stream=[IO.File]::Create($path)
    try {$encoder.Save($stream)} finally {$stream.Dispose()}
    $path
}


