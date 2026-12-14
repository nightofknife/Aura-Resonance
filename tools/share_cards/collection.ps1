using namespace System.Windows
using namespace System.Windows.Media
using namespace System.Windows.Media.Imaging

param(
    [string]$OutputDir = "$PSScriptRoot/output/collection",
    [string]$HistoryFile,
    [string]$AvatarFile,
    [string]$PersonalTitle = 'rank07',
    [switch]$ExportArtwork
)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName PresentationCore,PresentationFramework,WindowsBase
. "$PSScriptRoot/drawing.ps1"
. "$PSScriptRoot/portrait.ps1"
. "$PSScriptRoot/badges.ps1"
$catalog = Get-Content "$PSScriptRoot/titles.json" -Raw | ConvertFrom-Json
$root = [IO.Path]::GetFullPath($OutputDir)
$sections=@{
    rank=@('列车长欧气鉴定','LUCK CERTIFICATE','crown','medal')
    ten=@('十连奇迹纪念票','TEN PULL EXPRESS','egg','sun')
    streak=@('一发入魂特快券','LIGHTNING EXPRESS','bolt','clover')
    pity=@('保底救济申请表','RELIEF OFFICE','anchor','storm')
    up=@('乘员相遇纪念票','DESTINATION UNKNOWN','compass','heart')
    rail=@('铁路荣誉授勋状','RAILWAY HONOURS','train','diamond')
    secret=@('隐藏成就通行证','MIDNIGHT SPECIAL','moon','planet')
}
# Ink, accent, paper, secondary ink and warm highlight.
$schemes=@{
    ivory='282742 AB7329 FCF5E8 756054 FFE4A1'
    gold='FFF2CD F2C378 0B1821 D9B780 FFFFF0'
    jade='D9FFEC 61E8C0 082E30 A3CFC6 FFF2C3'
    royal='F8F1FF CCA4FC 271A46 DBC6EE FFE199'
    blue='F2F8FF 95CEFF 112B57 B6CFEC FFE1AC'
    coral='FFEFE5 FF997B 451C29 F7B9A8 FFE799'
    day='183449 B45433 F7EDD8 576367 FFE0A0'
    sand='492C1B A64A23 EED6AE 85502A FFEAC0'
    red='322822 AE3025 F4EBD6 715344 FFD4A2'
    carbon='252B30 555D66 EBEAE6 494E52 FFFFFF'
    crimson='FFE8DB FF7859 301A26 E0A89E FFD9A6'
    night='E7EDFF 93ABFF 10152F B0B8EB F9D3FF'
    rose='581831 B72758 FDE9E4 91405D FFF6CC'
    sea='123D3B 16735D E2F4E9 35605F FFEB9D'
}
$themes=@{
    rank='ivory gold royal coral jade blue day sand crimson red carbon red red'
    ten='gold coral ivory royal jade blue crimson rose'
    streak='jade gold blue royal ivory coral night gold'
    pity='red carbon sand red carbon red sand red carbon red sand red'
    up='rose sea day blue crimson royal jade rose gold red'
    rail='day sea blue gold royal ivory coral jade sand red carbon crimson blue jade night gold'
    secret='night royal blue jade night coral crimson rose sea royal gold night'
    extra='ivory gold jade royal blue coral night day'
}
$averages=16,19,23,27,31,36,40,45,50,55,60,68,74
function Draw-Avatar($cx,$cy,$radius,$sad) {
    $ellipse=[EllipseGeometry]::new([Point]::new($cx,$cy),$radius,$radius)
    $dc.PushClip($ellipse)
    if($photo){
        $dc.DrawImage($photo,[Rect]::new(($cx-$radius),($cy-$radius),($radius*2),($radius*2)))
    }else{
        Oval $cx $cy $radius $radius $shine
        MoveTo ($cx-$radius) ($cy-$radius)
        Zoom ($radius/200)
        Draw-Conductor $sad
        $dc.Pop();$dc.Pop()
    }
    $dc.Pop()
    Oval $cx $cy $radius $radius Transparent $accent 5
}
function Draw-Seal($cx,$cy,$radius,$icon) {
    MoveTo $cx $cy
    Zoom ($radius/100)
    Oval 0 0 100 100 $paper $accent 5
    Oval 0 0 91 91 Transparent $accent 1.5
    MoveTo -82 -82
    Zoom .82
    Draw-Badge $icon $accent $paper $shine
    $dc.Pop();$dc.Pop();$dc.Pop();$dc.Pop()
}
function Draw-Perforation($y){
    for($x=44;$x -lt 1040;$x+=24){Rule $x $y ($x+11) $y $muted 2}
    foreach($x in 24,1056){Oval $x $y 17 17 $paper $accent 3}
}
function Draw-Frame {
    Box 0 0 1080 1440 $paper
    Box 24 24 1032 1392 Transparent $accent 3
    Box 37 37 1006 1366 Transparent $muted 1
    foreach($i in 0..3){
        MoveTo @(37,1043,1043,37)[$i] @(37,37,1403,1403)[$i]
        Turn ($i*90) 0 0
        Shape 'M0,112 V0 H112 L89,12 H43 L12,43 V89 Z' $accent
        Star 29 29 14 $accent
        $dc.Pop();$dc.Pop()
    }
    Emblem 540 94 $accent $paper
    TypeLine 'A U R A    R E S O N A N C E' 254 94 18 $foreground 'Georgia' 290
    TypeLine $section[1] 830 94 20 $foreground 'Georgia' 295 $true
    Rule 82 154 998 154 $accent 2
    Rule 100 161 980 161 $accent 1
}
function Draw-Footer {
    Draw-Perforation 1212
    TypeLine $entry.quote 540 1273 38 $foreground 'KaiTi' 905
    Barcode 420 1327 $accent
    TypeLine $serial 217 1343 23 $muted 'Consolas' 250 $true
    TypeLine $caption 858 1342 23 $muted 'Microsoft YaHei' 306
}
function Draw-Stats($y) {
    $avg=Average $record
    $rate=if($record.total){($record.five*100.0/$record.total).ToString('F2',$culture)+'%'}else{'—'}
    $values=@($record.total.ToString('N0',$culture),$record.five,$rate)
    TypeLine $avg 496 ($y+64) 136 $accent 'Times New Roman' 460 $true
    TypeLine '抽' 767 ($y+81) 49 $accent 'SimSun' 100 $true
    TypeLine '平 均 每 个 五 星 所 需 抽 数' 540 ($y+160) 28 $foreground
    Rule 105 ($y+204) 975 ($y+204) $muted 1
    for($i=0;$i -lt 3;$i++){
        $x=240+300*$i
        TypeLine $values[$i] $x ($y+253) 48 $foreground 'Times New Roman' 260 $true
        TypeLine @('累计招募','五星乘员','五星出货率')[$i] $x ($y+310) 25 $muted
        if($i -lt 2){Rule ($x+150) ($y+230) ($x+150) ($y+328) $muted 1}
    }
}
function Draw-Certificate {
    Draw-Frame
    TypeLine $section[0] 540 238 64 $foreground 'SimSun' 900 $true
    for($i=0;$i -lt 80;$i++){
        Turn ($i*4.5) 740 539
        $len=if($i%5){6}else{14}
        Rule 740 312 740 (312+$len) $accent 2
        $dc.Pop()
    }
    Oval 740 539 233 233 Transparent $accent 2
    Draw-Avatar 740 539 206 $sad
    Draw-Seal 896 691 70 $symbol
    Draw-Seal 280 394 68 $symbol2
    $rankInk=if($foil){$prism}else{$accent}
    TypeLine $entry.rank 280 545 144 $rankInk 'Georgia' 362 $true
    TypeLine $entry.title 280 683 77 $foreground 'SimSun' 410 $true
    Rule 97 796 983 796 $accent
    Star 540 796 23 $accent
    Draw-Stats 831
    Draw-Footer
}
function Draw-Form {
    Box 0 0 1080 1440 $paper
    $random=[Random]::new(720)
    for($i=0;$i -lt 3500;$i++){
        Box ($random.Next(1080)) ($random.Next(1440)) ($random.Next(1,6)) 1 '#206D573E'
    }
    Box 27 24 1026 1392 Transparent $muted 1
    foreach($x in 49,1031){
        for($y=59;$y -lt 1400;$y+=49){Oval $x $y 7 7 '#24000000' $muted 1}
    }
    Emblem 540 86 $foreground $paper
    TypeLine '铁路乘员招募保障委员会' 540 167 42 $foreground 'SimSun' 900 $true
    Rule 78 212 1002 212 $accent 6
    Rule 78 224 1002 224 $accent 2
    $heading=if($isRank){'特困列车长救济申请表'}else{'保底受害者认定书'}
    TypeLine $heading 540 299 78 $foreground 'SimSun' 925 $true
    Box 80 373 920 806 Transparent $foreground 4
    Rule 678 373 678 690 $foreground
    Rule 80 482 678 482 $foreground
    TypeLine '认定称号' 235 426 37 $foreground 'SimSun' 205 $true
    TypeLine $label 527 426 32 $accent 'Microsoft YaHei' 239 $true
    TypeLine $entry.title 379 582 76 $accent 'SimSun' 546 $true
    Turn -4 837 529
    Box 709 390 270 287 '#40000000'
    Box 701 383 270 287 '#FFFBEE' $muted 1
    Draw-Avatar 836 526 120 $true
    Turn -16 724 396
    Box 669 375 135 35 '#A4D3BF94'
    $dc.Pop();$dc.Pop()
    Rule 80 690 1000 690 $foreground 3
    if($isRank){
        Draw-Stats 751
        Turn -13 868 788
        Box 788 737 160 102 Transparent $accent 5
        Box 795 744 146 88 Transparent $accent 1
        TypeLine '情况属实' 868 769 31 $accent 'SimSun' 136 $true
        TypeLine '建议救济' 868 807 31 $accent 'SimSun' 136 $true
        $dc.Pop()
    }else{
        TypeLine '申 请 事 由' 540 752 34 $foreground 'SimSun' 700 $true
        TypeLine $entry.rule 540 852 57 $foreground 'KaiTi' 836
        Rule 80 940 1000 940 $foreground 2
        Draw-Seal 203 1058 79 $symbol
        TypeLine '审核意见' 466 1019 32 $muted 'FangSong'
        TypeLine '情况属实' 466 1093 50 $foreground 'KaiTi'
        Turn -10 810 1061
        Box 665 995 290 132 Transparent $accent 6
        Box 673 1003 274 116 Transparent $accent 2
        TypeLine '建议救济' 810 1057 56 $accent 'SimSun' 245 $true
        $dc.Pop()
    }
    TypeLine $entry.quote 540 1248 41 $foreground 'KaiTi' 900
    Rule 84 1307 996 1307 $muted
    TypeLine $serial 225 1352 24 $muted 'Consolas'
    TypeLine 'AURA RESONANCE' 540 1352 21 $foreground 'Georgia' 300 $true
    TypeLine $caption 840 1352 23 $muted 'Microsoft YaHei' 273
}
function Draw-Ticket {
    Draw-Frame
    if($foil){
        $rng=[Random]::new(117*$number)
        for($i=0;$i -lt 93;$i++){
            $x=$rng.Next(62,1018)
            $y=$rng.Next(298,794)
            if($x -gt 295 -and $x -lt 785){continue}
            $dc.PushOpacity($rng.Next(2,8)/10)
            Star $x $y ($rng.Next(2,11)) $prism
            $dc.Pop()
        }
    }
    TypeLine $section[0] 540 232 52 $foreground 'SimSun' 900 $true
    # Engraved sunburst and winged rail medallion.
    for($i=0;$i -lt 96;$i++){
        Turn ($i*3.75) 540 549
        $length=if($i%4){9}else{25}
        Rule 540 315 540 (315+$length) $accent 2
        $dc.Pop()
    }
    foreach($mirror in -1,1) {
        MoveTo 540 549
        $dc.PushTransform([ScaleTransform]::new($mirror,1))
        Shape 'M205,-67 H438 L401,-31 H219 Z M224,-18 H389 L360,11 H224 Z M221,24 H343 L316,49 H214Z' $accent
        Shape 'M221,-55 H411 M236,-7 H365 M237,35 H316' Transparent $paper 3
        Star 340 -132 27 $accent
        Star 277 -176 11 $foreground
        Star 290 121 16 $accent
        $dc.Pop();$dc.Pop()
    }
    Oval 540 549 205 205 Transparent $accent 4
    Draw-Avatar 540 549 193 $sad
    Draw-Seal 706 679 86 $symbol
    $titleBrush=if($foil){$prism}else{$foreground}
    TypeLine $entry.title 540 870 94 $titleBrush 'SimSun' 900 $true
    Rule 100 974 980 974 $accent
    Box 399 944 282 60 $paper
    TypeLine '解 锁 条 件' 540 973 31 $muted 'Microsoft YaHei' 260 $true
    TypeLine $entry.rule 540 1077 52 $foreground 'Microsoft YaHei' 888 $true
    Star 540 1163 16 $accent
    Rule 345 1163 505 1163 $muted 1
    Rule 575 1163 735 1163 $muted 1
    Draw-Footer
}
function PrismBrush($stops){
    $gradient=[LinearGradientBrush]::new()
    $gradient.StartPoint=[Point]::new(0,.2)
    $gradient.EndPoint=[Point]::new(1,.8)
    for($i=0;$i -lt $stops.Count;$i++){
        $gradient.GradientStops.Add([GradientStop]::new((Ink $stops[$i]).Color,($i/($stops.Count-1))))
    }
    $gradient.Freeze()
    return $gradient
}
$prism=PrismBrush @('#FFCC74','#FFF8D0','#91FFFA','#D6C7FF','#FFADDD','#FFF4C2','#94F8FF','#B4CAFF','#FFD0FD')
$flame=[RadialGradientBrush]::new((Ink '#CCFFFFFF').Color,(Ink '#00A0DDFF').Color)
function Draw-Foil {
    Box 12 12 1056 1416 Transparent $prism 16
    Box 32 32 1016 1376 Transparent $prism 3
    $dc.PushOpacity(.11)
    Shape 'M32,380 L384,32 H538 L32,538Z M32,591 L591,32 H620 L32,620Z M1048,490 V777 L417,1408 H130Z M1048,803 V826 L466,1408 H443Z' $prism
    $dc.Pop()
    foreach($pos in @(@(63,258,38),@(986,156,49),@(1030,958,35),@(82,1197,38),@(1009,1385,18),@(438,44,19),@(688,1398,29))){
        $x,$y,$size=$pos
        Oval $x $y ($size*1.7) ($size*1.7) $flame
        Star $x $y $size '#FFFFFF'
        Turn 45 $x $y
        Star $x $y ($size*.55) '#FFFFFF'
        $dc.Pop()
        Star ($x-35) ($y+37) 10 $prism
    }
    if(!$form){
        $cx=if($isRank){740}else{540}
        $cy=if($isRank){539}else{549}
        $radius=if($isRank){207}else{194}
        Oval $cx $cy $radius $radius Transparent $prism 7
        foreach($angle in 224,250,321,92,135){
            Turn $angle $cx $cy
            $xx=$cx+$radius
            Oval $xx $cy 51 51 $flame
            Star $xx $cy 36 White
            $dc.Pop()
        }
    }
}
function Save-Bitmap($bitmap,$path,$jpeg=$false){
    if($jpeg){
        $encoder=[JpegBitmapEncoder]::new()
        $encoder.QualityLevel=91
    }else{$encoder=[PngBitmapEncoder]::new()}
    $encoder.Frames.Add([BitmapFrame]::Create($bitmap))
    $stream=[IO.File]::Create($path)
    try{$encoder.Save($stream)}finally{$stream.Dispose()}
}
function Export-Card($entry,$personal=$false){
    $section=$sections[$entry.category]
    $number=[int]$entry.id.Substring($entry.id.Length-2)
    $series=$entry.id -replace '\d+$',''
    $isRank=$series -eq 'rank'
    $sad=($isRank -and $number -ge 8) -or $series -eq 'pity' -or $entry.id -in @('extra04','extra05','extra06','up01','up02','up03','up05','up06','up10','rail11','rail13','secret07')
    $form=$series -eq 'pity' -or ($isRank -and $number -ge 10)
    $foil=$entry.foil
    $theme=($themes[$series] -split ' ')[$number-1]
    if($foil -and !$form -and $theme -in 'ivory','day','rose','sea','sand','carbon','red'){$theme='night'}
    $foreground,$accent,$paper,$muted,$shine=($schemes[$theme] -split ' ') | ForEach-Object {'#'+$_}
    $symbol=$section[2+(($number-1)%2)]
    if($series -eq 'extra'){$symbol=@('sun','crown','clover','anchor','storm','moon','diamond')[$number-1]}
    if($series -eq 'rail' -and $number -le 6){$symbol='train'}
    if($series -eq 'ten' -and $number -gt 2){$symbol=@('sun','clover','planet','bolt','medal','crown')[$number-3]}
    $symbol2=if($sad){'storm'}elseif($number -le 4){'crown'}else{'clover'}
    if($isRank){$symbol=if($sad){'anchor'}else{'medal'}}
    if($ExportArtwork){
        $styles[$entry.id]=[ordered]@{
            Theme=$theme; Icon=$symbol; AccentIcon=$symbol2; Sad=$sad
        }
        return
    }
    $label=if($isRank){"评级  "+$entry.rank}else{"档案  "+$number.ToString('00')}
    $serial='AR   /   '+$entry.id.ToUpperInvariant()
    $caption=if($personal){'可查记录 · 手选称号'}elseif($isRank){'模拟数据'}else{'称号样卡'}
    if($foil){$caption='闪光款  /  '+$caption}
    $photo=$null
    if($personal){
        $record=$actual
        if($AvatarFile){$photo=[BitmapImage]::new([uri](Resolve-Path $AvatarFile).Path)}
    }elseif($isRank){$record=@{total=($averages[$number-1]*32);five=32}}
    $visual=[DrawingVisual]::new()
    $dc=$visual.RenderOpen()
    try {
        if($form){Draw-Form}elseif($isRank){Draw-Certificate}else{Draw-Ticket}
        if($foil){Draw-Foil}
    }finally{$dc.Close()}
    $bitmap=[RenderTargetBitmap]::new(1080,1440,96,96,[PixelFormats]::Pbgra32)
    $bitmap.Render($visual)
    if($personal){
        Save-Bitmap $bitmap (Join-Path (Split-Path $root) 'personal.png')
    }else{
        Save-Bitmap $bitmap "$root/cards/$($entry.id).png"
        $thumb=[TransformedBitmap]::new($bitmap,[ScaleTransform]::new(1/3,1/3))
        Save-Bitmap $thumb "$root/thumbs/$($entry.id).jpg" $true
    }
}
$rareIds=Get-Content "$PSScriptRoot/foil.json" -Raw | ConvertFrom-Json
if($ExportArtwork){
    $styles=[ordered]@{}
}else{
    foreach($dir in 'cards','thumbs'){ $null=New-Item -ItemType Directory -Force (Join-Path $root $dir) }
}
foreach($entry in $catalog){
    $entry | Add-Member -NotePropertyName foil -NotePropertyValue ($rareIds -contains $entry.id)
    Export-Card $entry
}
if($ExportArtwork){
    & "$PSScriptRoot/export-artwork.ps1" -Styles $styles -Schemes $schemes -Sections $sections
    return
}
if($HistoryFile){
    $history=Get-Content -LiteralPath $HistoryFile -Raw | ConvertFrom-Json
    $rows=@($history.groups.PSObject.Properties | ForEach-Object { $_.Value })
    $actual=@{total=$rows.Count;five=@($rows | Where-Object quality -ge 4).Count}
    $chosen=$catalog | Where-Object id -eq $PersonalTitle
    if(!$chosen){throw 'Choose an existing title id.'}
    Export-Card $chosen $true
}
$html=Get-Content "$PSScriptRoot/gallery.html" -Raw
$html.Replace('__CARDS_JSON__',($catalog | ConvertTo-Json -Compress)) | Set-Content "$root/index.html" -Encoding utf8
Write-Output "$root/index.html"

# A compact index for chat previews. Personal photos never enter the public gallery.
$sheet=[DrawingVisual]::new()
$dc=$sheet.RenderOpen()
try {
    Box 0 0 1152 1014 '#EAE4D9'
    $i=0
    foreach($id in 'rank02','ten05','pity08','up01','rail03','secret04'){
        $preview=[BitmapImage]::new([uri]"$root/thumbs/$id.jpg")
        $dc.DrawImage($preview,[Rect]::new((18+378*($i%3)),(18+498*[math]::Floor($i/3)),360,480))
        $i++
    }
}finally{$dc.Close()}
$board=[RenderTargetBitmap]::new(1152,1014,96,96,[PixelFormats]::Pbgra32)
$board.Render($sheet)
Save-Bitmap $board "$root/preview.png"
