using namespace System.Windows
using namespace System.Windows.Media
using namespace System.Windows.Media.Imaging

$culture = [Globalization.CultureInfo]::InvariantCulture
$colors = @{}
function Ink($color) {
    if ($color -is [Brush]) {return $color}
    if (!$colors.ContainsKey($color)) {
        $colors[$color] = [BrushConverter]::new().ConvertFromString($color)
        $colors[$color].Freeze()
    }
    return $colors[$color]
}
function Outline($color,$width) {
    if ($width -gt 0) {return [Pen]::new((Ink $color),$width)}
}
function Shape($path,$fill,$stroke='Transparent',$width=0) {
    $dc.DrawGeometry((Ink $fill),(Outline $stroke $width),[Geometry]::Parse($path))
}
function Oval($x,$y,$rx,$ry,$fill,$stroke='Transparent',$width=0) {
    $dc.DrawEllipse((Ink $fill),(Outline $stroke $width),[Point]::new($x,$y),$rx,$ry)
}
function Box($x,$y,$w,$h,$fill,$stroke='Transparent',$width=0) {
    $dc.DrawRectangle((Ink $fill),(Outline $stroke $width),[Rect]::new($x,$y,$w,$h))
}
function Rule($x,$y,$x2,$y2,$color,$width=2) {
    $dc.DrawLine([Pen]::new((Ink $color),$width),[Point]::new($x,$y),[Point]::new($x2,$y2))
}
function TypeLine($value,$x,$y,$size,$color,$font='Microsoft YaHei',$maxWidth=960,$bold=$false) {
    $weight = if($bold){[FontWeights]::Bold}else{[FontWeights]::Normal}
    $face = [Typeface]::new([FontFamily]::new($font),[FontStyles]::Normal,$weight,[FontStretches]::Normal)
    $line = [FormattedText]::new([string]$value,[Globalization.CultureInfo]::GetCultureInfo('zh-CN'),
        [FlowDirection]::LeftToRight,$face,$size,(Ink $color),1.0)
    if($line.Width -gt $maxWidth){$line.SetFontSize($size*$maxWidth/$line.Width)}
    $dc.DrawText($line,[Point]::new(($x-$line.Width/2),($y-$line.Height/2)))
}
function MoveTo($x,$y) {$dc.PushTransform([TranslateTransform]::new($x,$y))}
function Turn($degrees,$x,$y) {$dc.PushTransform([RotateTransform]::new($degrees,$x,$y))}
function Zoom($factor) {$dc.PushTransform([ScaleTransform]::new($factor,$factor))}
function Star($x,$y,$size,$color) {
    MoveTo $x $y
    Zoom ($size/20)
    Shape 'M0,-20 Q1,-2 13,0 Q1,2 0,20 Q-1,2 -13,0 Q-1,-2 0,-20Z' $color
    $dc.Pop(); $dc.Pop()
}
function Emblem($x,$y,$color,$bg) {
    MoveTo $x $y
    foreach($side in -1,1){
        $dc.PushTransform([ScaleTransform]::new($side,1))
        Shape 'M35,-18 H125 L114,-7 H35Z M35,-2 H104 L93,8 H35Z M35,13 H80 L69,22 H35Z' $color
        $dc.Pop()
    }
    Oval 0 0 35 35 $bg $color 2
    Shape 'M-19,12 V-14 Q-19,-25 0,-25 Q19,-25 19,-14 V12 L13,17 H-13Z M-13,-13 H13 V-2 H-13Z M-11,17 L-20,26 H-13 L-5,17Z M11,17 L20,26 H13 L5,17Z' $color
    Oval -11 8 3 3 $bg
    Oval 11 8 3 3 $bg
    $dc.Pop()
}
function Barcode($x,$y,$color) {
    $rng=[Random]::new(132)
    while($x -lt 660){
        $w=$rng.Next(1,6)
        Box $x $y $w 33 $color
        $x+=$w+$rng.Next(2,6)
    }
}
function Average($row) {
    if($row.five -le 0){return '—'}
    return ($row.total/[double]$row.five).ToString('F2',$culture)
}

