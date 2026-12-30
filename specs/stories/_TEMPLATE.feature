# status: ready
# card: PM-<n>
# specs: [<RULE-ID>, <RULE-ID>]
# allowed_paths: [<folder>/<folder>/**]
# replaces: []
@US-<n>
Feature: <What the user can do, in a few words>
  As a <kind of user>, I want <what they can do>, so that <why it matters to them>.

  Out of scope: <what this story does not do, so that nobody builds it>.

  @AC-1
  Scenario: <What a client observes, in one line>
    Given <the state before: the datasets, the records, the settings>
    When <what the user or a client does: a request, a command, an action in the app>
    Then <what they observe: the answer and its status code, what the command prints, what the app shows>

  @AC-2
  Scenario: <The next result, in one line>
    Given <...>
    When <...>
    Then <...>
