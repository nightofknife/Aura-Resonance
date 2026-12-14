using namespace System.Windows.Media
using namespace System.Globalization

# Invoked by collection.ps1 -ExportArtwork when the vector originals or themes change.
# The shipped application consumes only the resulting geometry and palettes.
param($Styles,$Schemes,$Sections)
$ErrorActionPreference='Stop'
$colorsByName=@{'#FF010101'='accent'; '#FF020202'='paper'; '#FF030303'='shine'}
function BrushName($brush){
    if(!$brush -or !$brush.Color.A){return ''}
    $name=$brush.Color.ToString()
    if($colorsByName.ContainsKey($name)){return $colorsByName[$name]}
    return $name
}
function Save-Drawing($node,[Matrix]$transform){
    if($node -is [DrawingGroup]){
        if($node.Transform){
            $child=$node.Transform.Value
            $child.Append($transform)
            $transform=$child
        }
        foreach($part in $node.Children){ Save-Drawing $part $transform }
    }elseif($node -is [GeometryDrawing]){
        $geometry=[PathGeometry]::CreateFromGeometry($node.Geometry)
        $layer=[ordered]@{Path=$geometry.ToString([CultureInfo]::InvariantCulture)}
        $fill=BrushName $node.Brush
        if($fill){$layer.Fill=$fill}
        if($node.Pen){
            $layer.Stroke=BrushName $node.Pen.Brush
            $layer.Width=$node.Pen.Thickness
        }
        if(!$transform.IsIdentity){$layer.Matrix=$transform.ToString([CultureInfo]::InvariantCulture)}
        $layer
    }else{ throw "Unsupported drawing $($node.GetType())" }
}
function Get-Layers($name){
    $visual=[DrawingVisual]::new()
    $dc=$visual.RenderOpen()
    try{
        switch($name){
            'happy' {Draw-Conductor $false}
            'sad' {Draw-Conductor $true}
            'emblem' {Emblem 0 0 '#010101' '#020202'}
            default {Draw-Badge $name '#010101' '#020202' '#030303'}
        }
    }finally{$dc.Close()}
    Save-Drawing $visual.Drawing ([Matrix]::Identity)
}
$art=[ordered]@{}
foreach($name in 'happy','sad','emblem','anchor','bolt','clover','compass','crown','diamond','egg','heart','medal','moon','planet','storm','sun','train'){
    $art[$name]=@(Get-Layers $name)
}
$book=[ordered]@{Styles=$Styles;Schemes=$Schemes;Sections=$Sections;Art=$art}
$book | ConvertTo-Json -Depth 10 -Compress | Set-Content "$PSScriptRoot/artwork.json" -Encoding utf8
