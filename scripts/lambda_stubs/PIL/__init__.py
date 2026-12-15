"""Stand-in for Pillow in the Lambda package (ADR 0012).

fastembed imports PIL when it loads, for its image models, which this demo never uses. The real
package is 22 MiB of the 250 MiB limit, so the build leaves it out and ships this stub. Any attempt
to actually use an image raises, loudly.
"""
