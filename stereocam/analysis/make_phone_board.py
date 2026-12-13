#!/usr/bin/env python3
"""Draw the ChArUco board as a picture to show full screen on a phone.

    python make_phone_board.py [charuco_phone.png]

Same pattern as ChArUco_7x5_15mm.pdf, turned to fit a phone held upright. The
size on screen depends on the phone, so measure it and give the measured value
to reconstruct.py with --square-mm. White is drawn light grey so that the screen
does not overexpose the cameras.
"""
import sys

import cv2
import numpy as np

SQUARE_PX = 220
WHITE = 180


def draw():
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    board = cv2.aruco.CharucoBoard((7, 5), 15.0, 11.0, dictionary)
    image = board.generateImage((7 * SQUARE_PX, 5 * SQUARE_PX), marginSize=0)
    image = cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)
    image = np.where(image > 127, WHITE, 0).astype(np.uint8)
    margin = int(0.3 * SQUARE_PX)
    return cv2.copyMakeBorder(image, margin, margin, margin, margin, cv2.BORDER_CONSTANT, value=WHITE)


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else "charuco_phone.png"
    cv2.imwrite(path, draw())
    print(f"Wrote {path}")
