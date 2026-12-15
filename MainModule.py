# This is a sample Python script.
import sys
import time

# Press Shift+F10 to execute it or replace it with your code.
# Press Double Shift to search everywhere for classes, files, tool windows, actions, and settings.
# coding=utf-8
print("loading")
import subprocess
import os, sys

print("loading2")


def main():
    while True:
        # try:
        process = subprocess.Popen(['D:/Python/Main.exe', 'main.py'])
        while True:
            if process.poll() is not None:
                print(process.poll())
                break
            else:
                print(process.poll())
                time.sleep(5)

        if process.poll() is None:
            process.terminate()
            print(process.poll())

        # except Exception as e:
        #   print(e)


main()
# pyinstaller -F main.py  打包程序
