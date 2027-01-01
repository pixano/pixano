# TIFFs where 0 is white

Each file holds the pixels of `pixels_of(dtype, 17, 19)` (`tests/datasets/_value_image_files.py`), of the
type that its name gives, with the PhotometricInterpretation 0: a screen shows their 0 white. `write_tiff`
wrote these pixels without compression, with the tag 262 at 0, and libtiff 4.7.2 wrote them again as
`tiffcp <arguments> copy.tif <file>`:

| File | Arguments |
| --- | --- |
| `white_uint8_lzw_strips.tif` | `-c lzw -r 3` |
| `white_uint8_lzw_tiles.tif` | `-c lzw -t -w 16 -l 16` |
| `white_uint8_lzw2_strips.tif` | `-c lzw:2 -r 3` |
| `white_uint8_lzw2_tiles.tif` | `-c lzw:2 -t -w 16 -l 16` |
| `white_uint8_zip_strips.tif` | `-c zip -r 3` |
| `white_uint8_zip_tiles.tif` | `-c zip -t -w 16 -l 16` |
| `white_uint8_packbits_strips.tif` | `-c packbits -r 3` |
| `white_uint8_packbits_tiles.tif` | `-c packbits -t -w 16 -l 16` |
| `white_int8_lzw_strips.tif` | `-B -c lzw -r 3` |
| `white_int8_lzw_tiles.tif` | `-8 -B -c lzw -t -w 16 -l 16` |
| `white_int8_lzw2_strips.tif` | `-B -c lzw:2 -r 3` |
| `white_int8_lzw2_tiles.tif` | `-8 -B -c lzw:2 -t -w 16 -l 16` |
| `white_int8_zip_strips.tif` | `-B -c zip -r 3` |
| `white_int8_zip_tiles.tif` | `-8 -B -c zip -t -w 16 -l 16` |
| `white_int8_packbits_strips.tif` | `-B -c packbits -r 3` |
| `white_int8_packbits_tiles.tif` | `-8 -B -c packbits -t -w 16 -l 16` |
| `white_uint16_lzw2_tiles.tif` | `-c lzw:2 -t -w 16 -l 16` |
| `white_int16_zip_strips.tif` | `-B -c zip -r 3` |
| `white_int32_packbits_tiles.tif` | `-c packbits -t -w 16 -l 16` |
| `white_float32_lzw3_strips.tif` | `-c lzw:3 -r 3` |
| `white_float64_zip_tiles.tif` | `-8 -B -c zip -t -w 16 -l 16` |

`-r 3` writes strips of 3 rows, and `-t -w 16 -l 16` tiles of 16 × 16 pixels, which the image cuts. `-B`
writes the high byte first, and `-8` a BigTIFF. `zip` is Deflate, and the number after the colon the
predictor: 2 for horizontal differencing, 3 for the floating-point predictor. The 8-bit files hold each of
their 256 numbers. libtiff's own copy of each without compression (`tiffcp -c none`) holds the same pixels.

The tests write `white_uint8_lzw_strips.tif`, a classic TIFF whose low byte comes first, and
`white_int8_packbits_tiles.tif`, a BigTIFF whose high byte comes first, again with their tag 262 given twice,
0 then 1, as a broken writer leaves it (`write_entries`): libtiff reads the first entry.
