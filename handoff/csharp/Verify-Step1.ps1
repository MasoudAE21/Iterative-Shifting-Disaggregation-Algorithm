# Compare the two serialized solver runs with the portable eight-day fixture.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string] $ActualPath
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Assert-ArrayLength($Values, $ExpectedLength, $Location) {
    if ($Values -isnot [array] -or $Values.Length -ne $ExpectedLength) {
        throw "$Location must be an array of length $ExpectedLength."
    }
}

function Compare-Vector($ActualValues, $ExpectedValues, $Location) {
    Assert-ArrayLength $ActualValues $ExpectedValues.Length $Location
    for ($i = 0; $i -lt $ExpectedValues.Length; $i++) {
        $value = $ActualValues[$i]
        # ConvertFrom-Json represents JSON numbers as integral or floating-point values.
        if ($value -isnot [int] -and $value -isnot [long] -and
            $value -isnot [decimal] -and $value -isnot [double]) {
            throw "$Location[$i] must be a JSON number."
        }
        $expected = [double] $ExpectedValues[$i]
        $tolerance = 1e-8 + 1e-10 * [Math]::Abs($expected)
        if ([double]::IsNaN($value) -or [double]::IsInfinity($value) -or
            [Math]::Abs($value - $expected) -gt $tolerance -or $value -lt 0) {
            throw "$Location[$i] expected $expected within $tolerance, received $value."
        }
    }
}

$fixture = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'core-example.json') -Raw | ConvertFrom-Json
$actual = Get-Content -LiteralPath $ActualPath -Raw | ConvertFrom-Json
$checked = 0
foreach ($stage in 'after_first_sweep', 'after_final_sweep') {
    $expectedBlock = $fixture.$stage
    $actualBlock = $actual.$stage
    Assert-ArrayLength $actualBlock.bill_days $fixture.bills.Length "$stage.bill_days"
    for ($bill = 0; $bill -lt $fixture.bills.Length; $bill++) {
        $id = $fixture.bills[$bill].id
        Compare-Vector $actualBlock.bill_days[$bill] $expectedBlock.bill_days[$bill] "$stage.bill_days[$bill] ($id)"
        $checked += $expectedBlock.bill_days[$bill].Length
    }
    Compare-Vector $actualBlock.aggregate $expectedBlock.aggregate "$stage.aggregate"
    $checked += $expectedBlock.aggregate.Length
}
Write-Output "Step 1 fixture passed ($checked values across two runs)."
