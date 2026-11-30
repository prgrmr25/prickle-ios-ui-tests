# Prickle iOS UI tests

This XCTest suite checks how Prickle's leaderboard-name dialog behaves with an iPhone software keyboard. It enters synthetic names and verifies which choice the dialog commits.

| Interaction | Expected result |
| --- | --- |
| Type Clover and tap Save while the keyboard is visible | One custom-name confirmation |
| Type Moss and press Return on the keyboard | One custom-name confirmation |
| Clear the field and tap Save | The profile name Fern is used |
| Tap the profile-name choice | The profile name Fern is used |

## Run against a compatible test application

Add `Tests/KeyboardTests.m` to an iOS UI Testing Bundle in Xcode. Select the application under test in the target settings, choose an iPhone simulator in portrait, disconnect its hardware keyboard, and run the KeyboardTests class.

The test application should launch into the dialog prefilled with Fern. Give a static-text accessibility element the identifier `SyntheticKeyboardProbe` and publish the following JSON properties in its accessibility value.

| Property | Value |
| --- | --- |
| `open`, `keyboard` | Whether the dialog and software keyboard are visible |
| `draft` | Current field text |
| `input`, `save`, `profile` | Each control's center as normalized window coordinates `{x, y}`, measured from the top left |
| `count`, `action`, `value` | Commit count, either `custom` or `profile`, and committed name |

The manually dispatched CI workflow uses a private simulator fixture for these tests. Its public result reports whether all four passed.
