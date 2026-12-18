**Pixel values of a view.** In `dataset.yaml`, a view of images or frames whose
pixels are measures, such as a depth, a temperature or a `.npy` array, can say
what its numbers are, with `pixel_values`: what they measure (`modality`), their
type in the files (`dtype`, such as `uint16` or `float32`), their unit and
conversion (`unit`, `scale`, `offset`), the valid ones (`valid_range`,
`invalid_values`) and the range to read the view on (`default_display_range`).
The analysis refuses a declaration that does not hold. The dataset keeps it with
its view, the export writes it back, and `GET /datasets`, `GET /datasets/{id}` and
`GET /datasets/{id}/info` answer it in each view, or `null`. It is given once, by
the import that creates the dataset: an `add` import declares the same, or nothing.
