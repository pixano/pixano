An import refuses a key that it does not read inside `schema` in `dataset.yaml`:
a view, an annotation, `record`, `entity` and `entity_dynamic_state` take only
`kind` and `attrs`, and a view also `pixel_values`. A misspelt key such as `atrs`
used to be skipped without a word.
