namespace Aura.Wpf;

internal sealed record DiveBoard(string Key, int Size, IReadOnlyList<string> Nodes, int? Player,
    int? Singularity, IReadOnlyList<int> Inspirations);
internal sealed record DiveAction(string Id, string Kind, string State, int? From, int? To,
    int? Axis, int? Layer, int? Sign);
internal sealed record DiveChoice(string Name, string Detail, string State, string Category = "");
internal sealed record DivePanel(string Kind, string Title, string Body, string Status,
    IReadOnlyList<DiveChoice> Choices, string Receipt, string Identity = "");
internal sealed record DiveMember(int Id, string Name);
internal sealed record DiveScene(string RunKey, int? Wins, int? Round, int? Plane, int? RoundsLeft,
    int? Moves, int? Rotations, int? InspirationCount, int? InspirationTotal, string Prediction,
    string Probability, string Phase, string Detail, DiveBoard? Board, DiveAction? Action,
    DivePanel? Panel, IReadOnlyList<DiveMember> Party, DivePanel? LastReceipt = null, string Strategy = "");
